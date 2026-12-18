/* JobPilot AI 应用前端(原生 JavaScript,无构建链) */
"use strict";

const API = "/api/v1";
const state = { profiles: [], sources: [], currentProfileId: null };

// ---------- 基础工具 ----------
async function api(method, url, body) {
  const opts = { method, headers: {} };
  if (body !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(API + url, opts);
  const text = await res.text();
  let data = {};
  try { data = text ? JSON.parse(text) : {}; } catch { data = { raw: text }; }
  if (!res.ok) {
    const detail = (data && typeof data.detail === "object") ? data.detail : data;
    const msg = detail.message || data.message || data.detail || `请求失败(${res.status})`;
    const err = new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
    err.status = res.status;
    err.payload = detail;
    throw err;
  }
  return data;
}

/** 站点要求人工验证:暂停自动操作,给出可操作提示(绝不代填/破解验证码) */
function showVerificationNotice(target, info) {
  if (!target) return;
  target.innerHTML = `
    <div class="callout warn">
      <strong>站点要求人工验证</strong>
      <div class="micro" style="margin-top:4px">${esc(info.message || "")}</div>
      <div class="micro" style="margin-top:2px">页面:${esc(info.page_title || info.page_url || "—")}</div>
      <div class="micro" style="margin-top:2px">${esc(info.policy || "")}</div>
      <div class="row-actions" style="margin-top:10px">
        <button class="btn btn-primary btn-sm" onclick="guardResolved()">我已完成验证,恢复自动操作</button>
        <button class="btn btn-secondary btn-sm" onclick="renderPage('sources')">刷新状态</button>
      </div>
    </div>`;
}

window.guardResolved = async function () {
  try {
    await api("POST", "/browser/guard/resolved", {});
    toast("已恢复自动操作");
    renderPage("sources");
  } catch (e) { toast(e.message); }
};

function toast(msg, ms = 2600) {
  const t = document.getElementById("toast");
  t.textContent = msg;
  t.classList.add("show");
  clearTimeout(t._timer);
  t._timer = setTimeout(() => t.classList.remove("show"), ms);
}

function openModal(html) {
  document.getElementById("modalBox").innerHTML = html;
  document.getElementById("modalBackdrop").classList.remove("hidden");
}
function closeModal() {
  document.getElementById("modalBackdrop").classList.add("hidden");
  document.getElementById("modalBox").innerHTML = "";
}
window.addEventListener("click", (e) => {
  if (e.target.id === "modalBackdrop") closeModal();
});
function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

const NAV_TITLES = {
  dashboard: ["工作台", "岗位进来后自动分析;你只需要看结果"],
  jobs: ["岗位发现", "统一岗位库 · 来源透明 · 采集后自动匹配"],
  resumes: ["我的简历", "上传即自动解析;内容直接用于匹配,不需要再抄一遍"],
  progress: ["求职进度", "投递状态由你确认;系统不会把打开链接误记为已投递"],
  sources: ["数据连接", "连接状态可审计;不提供 Cookie/密码输入"],
  settings: ["设置与隐私", "系统自检 · 数据导出与删除"],
  market: ["市场洞察", "岗位样本统计 · 技能需求信号 · 全部指标带样本口径与局限说明"],
  career: ["我的竞争力", "技能证据状态 · 目标岗位差距 · 准备度可解释"],
  growth: ["成长计划", "从能力缺口到可验收的任务;完成由你确认"],
  workshop: ["简历工坊", "基于事实库的受控表达;每条陈述关联事实 ID"],
};

function fmtSalary(s) {
  if (!s) return "面议";
  if (s.display) return s.display;
  if (s.min && s.max) return `${s.min}-${s.max} ${s.period === "day" ? "元/天" : s.period === "month" ? "元/月" : s.period}`;
  return "面议";
}
function fmtTime(iso) {
  if (!iso) return "—";
  // 后端统一存 UTC(ISO 8601,带 Z);展示一律转成本地时区
  const d = new Date(/[zZ]|[+-]\d{2}:?\d{2}$/.test(iso) ? iso : iso + "Z");
  if (Number.isNaN(d.getTime())) return String(iso).slice(0, 16).replace("T", " ");
  const now = new Date();
  const pad = (n) => String(n).padStart(2, "0");
  const hm = `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  const sameDay = (a, b) => a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate();
  if (sameDay(d, now)) return `今天 ${hm}`;
  const y = new Date(now);
  y.setDate(now.getDate() - 1);
  if (sameDay(d, y)) return `昨天 ${hm}`;
  const md = `${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  return d.getFullYear() === now.getFullYear() ? `${md} ${hm}` : `${d.getFullYear()}-${md}`;
}

/** 只取时间部分(用于紧凑布局) */
function fmtClock(iso) {
  const s = fmtTime(iso);
  return s.includes(":") ? s.slice(-5) : s;
}

// ---------- 通知 ----------
async function refreshNotifications() {
  try {
    const list = await api("GET", "/notifications?unread_only=true");
    const dot = document.getElementById("notifDot");
    if (dot) dot.classList.toggle("hidden", list.length === 0);
    return list;
  } catch { return []; }
}

document.getElementById("notifBtn").addEventListener("click", async () => {
  const list = await api("GET", "/notifications").catch(() => []);
  openModal(`
    <div class="modal-head"><h3>通知中心</h3><button class="modal-close" onclick="closeModal()">×</button></div>
    <div>${list.length ? list.map((n) => `
      <div class="list-row">
        <div>
          <strong>${esc(n.payload.title || n.type)}</strong>
          <div class="note">${esc(n.payload.notice || "")} ${n.payload.score ? "· 匹配 " + n.payload.score + " 分" : ""}</div>
          <div class="note">${esc(fmtTime(n.created_at))}${n.read_at ? " · 已读" : ""}</div>
        </div>
        ${n.payload.job_id ? `<button class="btn btn-quiet btn-sm" onclick="openJobDetail('${n.payload.job_id}')">查看岗位</button>` : ""}
      </div>`).join("") : '<p class="note">暂无通知</p>'}</div>
    <div class="modal-actions"><button class="btn btn-secondary btn-sm" id="markAllRead">全部标记已读</button></div>
  `);
  document.getElementById("markAllRead").onclick = async () => {
    await api("POST", "/notifications/read", {});
    closeModal(); refreshNotifications(); toast("已全部标记为已读");
  };
});

// ---------- SSE ----------
function connectSSE() {
  // 同一页面只保留一条 SSE;离开页面立即关闭,避免占用同源连接额度
  if (state.sse) { try { state.sse.close(); } catch {} state.sse = null; }
  const es = new EventSource(API + "/events");
  state.sse = es;
  es.onmessage = (ev) => {
    try {
      const data = JSON.parse(ev.data);
      if (data.type === "job.match") { toast(`新匹配岗位:${data.payload.title}(${data.payload.score} 分)`); refreshNotifications(); }
      // 后台自动分析跑完 → 不用刷新页面就能看到结果
      if (data.type === "analysis.done") {
        const p = data.payload || {};
        toast(`自动分析完成:${p.hard_passed || 0} 个岗位符合硬条件`);
        refreshNotifications();
        loadAnalysis().then(() => {
          const chip = document.querySelector(".page-actions .analysis-chip");
          if (chip) chip.outerHTML = analysisChipHtml(state.analysis);
          if (pageFromPath() === "dashboard") renderPage("dashboard");
        });
      }
    } catch {}
  };
  es.onerror = () => { /* 浏览器会自动重连;页面卸载时由 pagehide 主动关闭 */ };
  window.addEventListener("pagehide", () => { try { es.close(); } catch {} }, { once: true });
  window.addEventListener("beforeunload", () => { try { es.close(); } catch {} }, { once: true });
}

/** 智能复制:Clipboard API 仅在安全上下文可用(HTTP+非本机地址时不存在),逐级降级。 */
async function copyTextSmart(text, hintAfter) {
  const finish = (r) => { window.__lastCopyMethod = r.method; return r; };
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return finish({ ok: true, method: "clipboard" });
    }
  } catch {}
  try {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.left = "-9999px";
    ta.style.top = "0";
    ta.setAttribute("readonly", "");
    document.body.appendChild(ta);
    ta.focus();
    ta.select();
    ta.setSelectionRange(0, text.length);
    const ok = document.execCommand("copy");
    document.body.removeChild(ta);
    if (ok) return finish({ ok: true, method: "execCommand" });
  } catch {}
  openModal(`
    <div class="modal-head"><h3>请手动复制(全选后 Ctrl+C)</h3><button class="modal-close" onclick="closeModal()">×</button></div>
    <p class="note">浏览器未能直接写入剪贴板(HTTP 页面受限)。请点击下方文本框 → Ctrl+A → Ctrl+C:</p>
    <div class="field"><textarea id="copyFallback" readonly style="min-height:220px;font-family:Consolas,monospace"></textarea></div>
    ${hintAfter ? `<p class="note">${esc(hintAfter)}</p>` : ""}
    <div class="modal-actions"><button class="btn btn-primary" onclick="closeModal()">我已复制</button></div>`);
  const fb = document.getElementById("copyFallback");
  if (fb) {
    fb.value = text;
    fb.scrollTop = 0;           // 从 javascript: 开头显示,避免看起来像乱码片段
    fb.setSelectionRange(0, text.length);
  }
  setTimeout(() => {
    const el = document.getElementById("copyFallback");
    if (el) { el.focus(); el.setSelectionRange(0, el.value.length); el.scrollTop = 0; }
  }, 60);
  return finish({ ok: false, method: "manual" });
}

// ---------- 路由 ----------
const PAGE_KEYS = ["dashboard", "jobs", "resumes", "progress",
                   "sources", "settings", "market", "career", "growth", "workshop"];

function pageFromPath() {
  const m = location.pathname.match(/^\/app\/?([a-z-]*)$/);
  const key = m && m[1];
  return PAGE_KEYS.includes(key) ? key : "dashboard";
}

document.querySelectorAll(".side-link[data-nav]").forEach((btn) => {
  btn.addEventListener("click", () => renderPage(btn.dataset.nav));
});
// 移动端「更多」:侧边栏在窄屏下只留 4 项主任务,其余收进浮层
const sideMoreBtn = document.getElementById("sideMore");
if (sideMoreBtn) sideMoreBtn.addEventListener("click", openMoreSheet);

window.addEventListener("DOMContentLoaded", async () => {
  state.profiles = await api("GET", "/career-profiles").catch(() => []);
  if (state.profiles.length) state.currentProfileId = state.profiles[0].id;
  state.sources = await api("GET", "/sources").catch(() => []);
  await renderPage(pageFromPath());
  refreshNotifications();
  connectSSE();
  const gs = document.getElementById("globalSearch");
  if (gs) gs.addEventListener("keydown", async (e) => {
    if (e.key !== "Enter") return;
    state.searchKeyword = gs.value.trim();
    await renderPage("jobs");
    const f = document.getElementById("fKeyword");
    if (f) { f.value = state.searchKeyword; f.dispatchEvent(new Event("change")); }
  });
});

// 自动分析状态:采集/导入后由后台跑,这里只读结果。
// 不再有「AI Agent」页 —— 用户不需要下指令,也不需要点按钮启动分析链。
function analysisChipHtml(res) {
  const run = res && res.run;
  const ai = (res && res.ai) || { configured: false };
  const busy = run && ["queued", "running"].includes(run.status);
  const engine = !run ? "还未运行"
    : run.engine === "ai" ? "AI 解读"
    : run.engine === "mixed" ? "规则 + AI"
    : "规则统计";
  const when = run ? fmtTime(run.finished_at || run.started_at) : "岗位进来后自动开始";
  const ok = run && run.summary ? (run.summary.hard_passed || 0) : 0;
  return `<div class="analysis-chip${busy ? " busy" : ""}">
      <i class="dot${busy ? " pulse" : ""}"></i>
      <div class="analysis-chip-text">
        <strong>${busy ? "正在分析…" : esc(engine)}</strong>
        <small>${esc(when)}${run ? ` · 符合硬条件 ${ok} 个` : ""}${ai.configured ? " · AI 已配置" : " · 未配置 AI"}</small>
      </div>
      <button class="btn btn-quiet btn-sm" onclick="rerunAnalysis(this)" title="采集或导入后会自动分析,通常不必手动点">重跑</button>
    </div>`;
}

async function loadAnalysis() {
  state.analysis = await api("GET", "/analysis/latest")
    .catch(() => state.analysis || { run: null, ai: { configured: false } });
  return state.analysis;
}

// 分析链每一步的中文名(顺序即后端执行顺序)
const ANALYSIS_STEPS = {
  profile: "求职档案", match: "批量匹配", gap: "差距分析",
  market: "市场聚合", insights: "结论解读",
};

function analysisBandHtml(res) {
  const run = res && res.run;
  const ai = (res && res.ai) || { configured: false };
  if (!run) {
    return `<div class="empty-state" style="padding:var(--s5) 0">
      <strong>还没有分析结果</strong>
      <div class="micro" style="margin-top:6px">采集或导入一个岗位后会自动开始,不需要点按钮。</div>
      <div class="row-actions" style="justify-content:center;margin-top:12px;flex-wrap:wrap">
        <button class="btn btn-primary btn-sm" onclick="openPasteModal()">粘贴一个岗位</button>
        <button class="btn btn-secondary btn-sm" onclick="syncPublicJobs(this)">同步公开岗位</button>
      </div></div>`;
  }
  const steps = run.steps || [];
  const sm = run.summary || {};
  const mk = sm.market || {};
  const busy = ["queued", "running"].includes(run.status);
  const engine = run.engine === "ai" ? "AI 解读"
    : run.engine === "mixed" ? "规则统计 + AI 解读" : "规则统计";
  return `
    <div class="analysis-flow">${steps.map((s) => `
      <div class="analysis-step ${s.status === "ok" ? "ok" : "bad"}">
        <i></i><strong>${esc(ANALYSIS_STEPS[s.name] || s.name)}</strong>
        <small>${s.status === "ok" ? `${s.ms}ms` : "失败"}</small>
      </div>`).join("")}</div>
    <div class="analysis-meta">
      <span class="tag ${run.engine === "rule" ? "gray" : "green"}">${esc(busy ? "进行中" : engine)}</span>
      <span class="tag gray">${esc(fmtTime(run.finished_at || run.started_at))}</span>
      <span class="tag gray">匹配 ${sm.matched || 0} · 符合硬条件 ${sm.hard_passed || 0}</span>
      ${mk.sample_jobs != null ? `<span class="tag gray">市场样本 ${mk.sample_jobs} 条 / ${mk.window_days || 30} 天</span>` : ""}
      ${ai.configured ? "" : '<span class="tag yellow">未配置 AI:以下为规则结果</span>'}
    </div>
    <div class="insight-list">
      ${(() => {
        // 每次分析都会给同一岗位再产一条结论,重复堆叠会把真正要看的东西淹掉;
        // "薪资/技能分布"属于市场洞察,不该混在岗位解读里。
        const seen = new Set();
        const rows = [];
        for (const i of (run.insights || [])) {
          if (!i) continue;
          const subj = String(i.subject || "");
          if (/薪资|薪酬|技能需求|分布|市场/.test(subj)) continue;
          const k = subj.replace(/\s+/g, "");
          if (!k || seen.has(k)) continue;
          seen.add(k);
          rows.push(i);
        }
        return rows.slice(0, 8).map((i) => `
        <div class="insight-row">
          <span class="tag ${i.engine === "ai" ? "green" : "gray"}">${i.engine === "ai" ? "AI" : "规则"}</span>
          <div><strong>${esc(i.subject || "")}</strong><div class="note">${esc(i.text || "")}</div></div>
        </div>`).join("") || '<p class="note">这次没有产生结论。</p>';
      })()}
    </div>
    ${(mk.limitations || []).length
      ? `<div class="source-status-note">${(mk.limitations || []).map((l) => esc(l)).join(" · ")}</div>` : ""}
  `;
}

window.rerunAnalysis = async function (btn) {
  if (btn) { btn.disabled = true; btn.textContent = "已排队"; }
  try {
    await api("POST", "/analysis/run", { force: true });
    toast("已排队;分析在后台进行,结果会自动出现");
    setTimeout(async () => { await loadAnalysis(); const cur = pageFromPath(); renderPage(cur); }, 2500);
  } catch (e) {
    toast(e.message);
    if (btn) { btn.disabled = false; btn.textContent = "重跑"; }
  }
};

async function renderPage(page) {
  document.querySelectorAll(".side-link").forEach((b) => b.classList.toggle("active", b.dataset.nav === page));
  const [title, subtitle] = NAV_TITLES[page] || [page, ""];
  const analysis = await loadAnalysis();
  document.getElementById("mainContent").innerHTML = `
    <div class="page-head">
      <div><h1>${esc(title)}</h1><p>${esc(subtitle)}</p></div>
      <div class="page-actions">${analysisChipHtml(analysis)}</div>
    </div>
    <div id="pageBody"></div>
  `;
  // 深链同步(不触发整页刷新)
  if (location.pathname !== `/app/${page}`) {
    history.replaceState(null, "", page === "dashboard" ? "/app" : `/app/${page}`);
  }
  const renderers = {
    dashboard: renderDashboard, jobs: renderJobs,
    resumes: renderResumes, progress: renderProgress, sources: renderSources, settings: renderSettings,
    market: renderMarket, career: renderCareer, growth: renderGrowth, workshop: renderWorkshop,
  };
  try {
    await (renderers[page] || renderDashboard)();
  } catch (e) {
    const body = document.getElementById("pageBody");
    if (body) body.innerHTML = `<div class="empty-state">页面加载失败,请刷新重试。<div class="micro" style="margin-top:6px">${esc(e.message)}</div></div>`;
  }
}

// ---------- 求职档案(只读) ----------
// 用户 2026-12-14:"画像这个问题,多余了。"
// 它不再是一个要用户创建/填写的东西:简历解析后由后台自动派生一条,匹配直接用它。
// 这里只保留一个**只读视图**,让人能看见"系统从我简历里读到了什么";
// 要改就去改简历,不在这里重录一遍。
// 技能列表归一:历史数据里存过一整串拼接值(无分隔符),
// 读出来要拆成独立标签,否则界面上是一个巨大的"技能"。
function splitSkillList(value) {
  if (value == null) return [];
  if (Array.isArray(value)) return value.flatMap(splitSkillList);
  const text = String(value).trim();
  if (!text) return [];
  const sep = text.split(/[,，、;；/|｜\n]+/).map((s) => s.trim()).filter(Boolean);
  if (sep.length > 1) return [...new Set(sep)];
  const blob = sep[0];
  if (blob.length > 20) {
    const camel = blob.split(/(?<=[a-z0-9])(?=[A-Z])/).map((s) => s.trim()).filter(Boolean);
    if (camel.length > 1) return camel;
  }
  return [blob];
}

async function openProfileModal() {
  const draft = await api("GET", "/career-profiles/draft").catch(() => ({ available: false }));
  const profile = (state.profiles || [])[0] || null;
  if (!draft.available && !profile) {
    openModal(`
      <div class="modal-head"><h3>还没有求职档案</h3><button class="modal-close" onclick="closeModal()">×</button></div>
      <p class="note">求职档案由简历自动生成:上传一份简历后,技能、经历、期望城市与薪资会自动读出来,
        并直接用于岗位匹配 —— 你不需要再填一遍。</p>
      <div class="modal-actions"><button class="btn btn-secondary" onclick="closeModal()">稍后</button>
        <button class="btn btn-primary" onclick="closeModal();renderPage('resumes')">去上传简历</button></div>
    `);
    return;
  }
  const p = profile || {};
  const prefs = p.preferences || {};
  const skills = splitSkillList(p.skills).slice(0, 24);
  const exp = (p.experience || []).slice(0, 6);
  const certs = (p.certificates || []).map((c) => (typeof c === "string" ? c : c && c.name)).filter(Boolean);
  const cities = (prefs.cities || []).join(" / ") || "未识别";
  const salary = prefs.salary_min ? `≥ ${prefs.salary_min} 元/${prefs.salary_period === "year" ? "年" : prefs.salary_period === "day" ? "天" : "月"}` : "未识别";
  const typeLabel = p.profile_type === "blue_collar" ? "蓝领 / 技能型" : p.profile_type === "hybrid" ? "白领 + 蓝领" : "白领 / 专业人才";
  const provenance = (draft && draft.field_provenance) || {};
  const confOf = (k) => {
    const meta = provenance[k];
    if (!meta || meta.confidence == null) return "";
    return `<span class="tag gray">置信 ${Math.round(meta.confidence * 100)}%</span>`;
  };
  openModal(`
    <div class="modal-head"><h3>求职档案(来自简历,只读)</h3><button class="modal-close" onclick="closeModal()">×</button></div>
    <div class="callout" style="margin-bottom:var(--s4)">
      <strong>这份档案是系统从你的简历里读出来的</strong>
      <div class="micro" style="margin-top:4px">匹配、差距分析、成长计划都用它。要改内容请直接改简历后重新上传,不需要在这里再填一遍。</div>
    </div>
    <div class="profile-archive">
      <div class="archive-row"><span>求职目标</span><b>${esc(p.title || "未识别")}</b></div>
      <div class="archive-row"><span>职业类型</span><b>${esc(typeLabel)}</b></div>
      <div class="archive-row"><span>期望城市</span><b>${esc(cities)} ${confOf("expected_city")}</b></div>
      <div class="archive-row"><span>期望薪资</span><b>${esc(salary)} ${confOf("expected_salary")}</b></div>
    </div>
    <div class="field"><label>技能 ${confOf("skills")}</label>
      <div class="tag-cloud">${skills.length ? skills.map((s) => `<span class="tag">${esc(s)}</span>`).join("") : '<span class="note">简历里没有识别到技能</span>'}</div></div>
    ${certs.length ? `<div class="field"><label>证书</label><div class="tag-cloud">${certs.map((c) => `<span class="tag gray">${esc(c)}</span>`).join("")}</div></div>` : ""}
    <div class="field"><label>经历 ${confOf("experience")}</label>
      ${exp.length ? exp.map((e) => {
        // 历史脏数据:经历曾被存成字符串(或逐字拆开的单字符数组)。
        // 字符串直接当对象渲染会让每个字单独成一行(截图里的"智/能/工/单")。
        if (typeof e === "string") return `<div class="archive-exp"><span class="note">${esc(e)}</span></div>`;
        const head = [e.org, e.role, e.period].filter(Boolean).join(" · ");
        return `
        <div class="archive-exp">
          ${head ? `<strong>${esc(head)}</strong>` : ""}
          ${Array.isArray(e.details) && e.details.length ? `<span class="note">${esc(e.details.join("；"))}</span>` : ""}
        </div>`;
      }).join("") : '<span class="note">简历里没有识别到经历</span>'}
    </div>
    <div class="modal-actions">
      <button class="btn btn-secondary" onclick="closeModal()">关闭</button>
      <button class="btn btn-primary" onclick="closeModal();renderPage('resumes')">去我的简历修改</button>
    </div>
  `);
}

// ---------- 工作台(原型同款组件结构) ----------
async function renderDashboard() {
  const body = document.getElementById("pageBody");
  body.innerHTML = '<p class="note">加载中…</p>';
  const [jobs, notifications, applications, sources] = await Promise.all([
    api("GET", "/jobs?limit=100").catch(() => []),
    api("GET", "/notifications?unread_only=true").catch(() => []),
    api("GET", "/applications").catch(() => []),
    api("GET", "/sources").catch(() => []),
  ]);
  const activeJobs = jobs.filter((j) => j.status === "active");
  const matches = await fetchMatches();
  const jobById = Object.fromEntries(activeJobs.map((j) => [j.id, j]));
  const recommends = matches
    .filter((m) => m.hard_passed)
    .sort((a, b) => b.score_display - a.score_display)
    .slice(0, 3)
    .map((m) => ({ m, j: jobById[m.job_id] || null }));
  const following = applications.filter((a) => ["applied", "viewed", "contacting", "interview_scheduled"].includes(a.status)).length;
  // 「监测任务」页已移除,这里改为展示当日新增岗位数(仍是真实入库数据)
  const todayStr = new Date().toDateString();
  const todayNew = activeJobs.filter((j) => {
    if (!j.first_seen_at) return false;
    const d = new Date(/[zZ]|[+-]\d{2}:?\d{2}$/.test(j.first_seen_at) ? j.first_seen_at : j.first_seen_at + "Z");
    return !Number.isNaN(d.getTime()) && d.toDateString() === todayStr;
  }).length;
  const sourceLogo = (s) => `<div class="source-logo ${s.name.includes("公共") ? "green" : s.name.includes("鱼泡") ? "orange" : ""}">${esc(s.name.slice(0, 1))}</div>`;
  body.innerHTML = `
    ${!state.profiles.length ? `<div class="card panel callout" style="margin-bottom:var(--s4);display:flex;align-items:center;gap:var(--s4);flex-wrap:wrap">
      <div style="flex:1;min-width:200px"><strong>先放一份简历</strong> · 系统会从简历自动建立求职档案;岗位一进来就自动匹配,不需要你逐项填写。</div>
      <button class="btn btn-primary btn-sm" onclick="renderPage('resumes')">去上传简历</button></div>` : ""}
    <div class="stat-grid">
      <div class="card stat-card"><div class="stat-top">岗位库总数</div><div class="stat-number">${activeJobs.length}</div><div class="stat-foot">当前有效岗位</div></div>
      <div class="card stat-card"><div class="stat-top">符合硬条件</div><div class="stat-number">${matches.filter(m => m.hard_passed).length}</div><div class="stat-foot">来自当前求职目标</div></div>
      <div class="card stat-card"><div class="stat-top">待跟进机会</div><div class="stat-number">${following}</div><div class="stat-foot">已投递 / 沟通中 / 面试安排</div></div>
      <div class="card stat-card"><div class="stat-top">今日新增岗位</div><div class="stat-number">${todayNew}</div><div class="stat-foot">采集与同步入库</div></div>
    </div>
    <div class="overview-grid">
      <section class="card panel">
        <div class="panel-head"><h3>自动分析</h3><button class="text-link" onclick="rerunAnalysis(this)">重新分析 ↗</button></div>
        ${analysisBandHtml(state.analysis)}
        <div class="panel-head" style="margin-top:var(--s5)"><h3>为你发现的机会</h3><button class="text-link" data-nav="jobs">查看全部岗位 ↗</button></div>
        <div class="job-list">${recommends.length ? recommends.map(({ m, j }) => jobCardHtml(m, j)).join("") : `<div class="empty-state">
              <strong style="font-size:13.5px">这里还没有内容</strong>
              <div class="micro" style="margin-top:6px">三步之内就能开始,任选一种:</div>
              <div class="row-actions" style="justify-content:center;margin-top:12px;flex-wrap:wrap">
                <button class="btn btn-primary btn-sm" onclick="syncPublicJobs(this)">同步公开岗位</button>
                <button class="btn btn-secondary btn-sm" onclick="openPasteModal()">粘贴一个岗位</button>
                <button class="btn btn-quiet btn-sm" onclick="renderPage('resumes')">上传简历</button>
              </div>
              <div class="micro" style="margin-top:10px">在任意招聘页 Ctrl+A / Ctrl+C,回到这里按 <b>Ctrl+V</b> 会直接弹出采集窗。</div>
              <div class="micro" style="margin-top:4px">匹配分是辅助筛选信号,不代表录用概率。</div>
            </div>`}</div>
      </section>
      <aside class="card panel">
        <div class="panel-head"><h3>数据来源状态</h3><button class="text-link" data-nav="sources">管理 ↗</button></div>
        <div class="connector-list">${sources.slice(0, 4).map((s) => `
          <div class="connector-row">
            ${sourceLogo(s)}
            <div class="connector-info"><strong>${esc(s.name)}</strong><small>${esc((s.capabilities && s.capabilities.note) || "").slice(0, 26)}</small></div>
            <span class="status-text ${s.capabilities && s.capabilities.manual_sync ? "" : "manual"}">${s.capabilities && s.capabilities.manual_sync ? "可同步" : "手动模式"}</span>
          </div>`).join("")}</div>
        <div class="source-status-note">手动导入、插件采集与公开同步的岗位都会立即进入自动分析流程。</div>
      </aside>
    </div>`;
  bindNavLinks(body);
}

// ---------- 岗位描述排版 ----------
// 抓来的是整段纯文本:顶部一排技能标签 → 【岗位职责】→ 1、/①② 编号项 → - 子项。
// 之前整段塞进等宽盒子里,读起来像日志。这里渲染成:标签 + 小标题 + 有序/无序列表。
const JD_HEAD_RE = /^【?(岗位职责|工作职责|职位描述|任职要求|任职资格|职位要求|岗位要求|职责描述|任职条件|工作内容|加分项|优先条件|我们提供|福利待遇|岗位亮点|岗位信息|其他信息)】?\s*[:：]?$/;
const JD_NUM_RE = /^(\d{1,2})\s*[、.．)）]\s*(.+)$/;
const JD_CIRCLE_RE = /^([①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮])\s*(.+)$/;
const JD_BULLET_RE = /^[-•·*—]\s*(.+)$/;

function renderJdHtml(text) {
  // 去掉零宽字符:BOSS 的正文里夹着 \u200b 之类,JS 的 trim() 不把它们当空白,
  // 于是渲染成一串"看不见但占高度"的空段落(实测描述框顶部出现大片空白)。
  const cleanText = String(text || "")
    .replace(/[\u200b-\u200f\u2060\ufeff]/g, "")
    .replace(/\r\n?/g, "\n");
  // 只保留含可见字符的行:\u2800(盲文空位)/\u3164(韩文填充)这类占位符
  // 不是空白、trim 不掉,渲染出来就是看不见却占高度的空行(用户截图里的空白)
  const VISIBLE = /[0-9A-Za-z\u00c0-\u024f\u3040-\u30ff\u4e00-\u9fff\uFF00-\uFFEF.,;:!?()[\]{}<>/\\|@#$%&*+=_~^\-、。，；：！？《》（）【】]/;
  let lines = cleanText.split("\n").map((s) => s.trim()).filter((s) => s && VISIBLE.test(s));
  if (!lines.length) return '<p class="note">没有抓到岗位描述正文。</p>';

  // 去掉开头的招聘者卡片/标签元信息:
  // 「周肇星 / 刚刚活跃 / 某某公司 · 人事主管 / 3-5年、本科 / 在线教育 / 20-99人」
  // 只丢明确命中的行;遇到带「：」「【】」「一、」或较长的行立即停止,
  // 避免把「薪资范围：面议」「一、核心技能要求」这类真实内容一起删掉
  // (上一版"一路丢到第一个结构性行"就误删过)。
  const JD_META_RE = /^(?:.{0,24}[·•].{0,16}|(?:刚刚|今日|本周|近期)?活跃|\d+(?:-\d+)?年(?:[、,，]?\s*(?:本科|大专|硕士|博士|中专|高中))?|本科|大专|硕士|博士|中专|高中|学历不限|\d+(?:-\d+)?人(?:以上)?|[^\s:：【】、。；;]{2,4})$/;
  // 开头的技能标签块(TypeScript / CSS / Vue / 网络运维…)也一起丢掉:
  // 短词、无标点、不是小节标题。遇到带「：」「【】」「、」或较长的行就停,
  // 保证「薪资范围：面议」这类真实内容不被删。
  const headNoise = (l) => !JD_HEAD_RE.test(l) && JD_META_RE.test(l)
    || (l.length <= 14 && !/[:：【】、。；;]/.test(l) && !/^\d/.test(l) && !JD_HEAD_RE.test(l));
  let lead = 0;
  while (lead < lines.length && lead < 15 && headNoise(lines[lead])) lead += 1;
  // 不能裁到什么都不剩:全是短行(一串技能标签)时宁可原样显示,
  // 否则界面上就是一条大片空白(用户截图里那个空盒子)。
  if (lead && lead < lines.length) lines = lines.slice(lead);

  // 「4、」这种只有序号没有内容的行,和下一行合并,
  // 否则会渲染成一个孤零零的编号 + 一个错位的段落(用户截图里就是这样)
  const merged = [];
  for (let i = 0; i < lines.length; i++) {
    const onlyNum = lines[i].match(/^(\d{1,2})\s*[、.．)）]$/);
    if (onlyNum && i + 1 < lines.length) {
      merged.push(`${onlyNum[1]}、${lines[i + 1]}`);
      i += 1;
      continue;
    }
    merged.push(lines[i]);
  }
  lines = merged;

  // 顶部那串短行(技能标签 / 3-5年、本科 / 在线教育 / 20-99人 / 招聘者姓名)
  // 已经在上一步"丢到第一个结构性行"时一起去掉了 —— 它们不属于职责正文。
  const tags = [];
  const body = lines;

  const html = [];
  let list = null;
  const flush = () => {
    if (!list) return;
    html.push(`<${list.type} class="jd-list">${list.items.join("")}</${list.type}>`);
    list = null;
  };
  for (const ln of body) {
    if (JD_HEAD_RE.test(ln)) {
      flush();
      html.push(`<h4 class="jd-head">${esc(ln.replace(/[【】]/g, "").replace(/[:：]\s*$/, ""))}</h4>`);
      continue;
    }
    let m = ln.match(JD_NUM_RE) || ln.match(JD_CIRCLE_RE);
    if (m) {
      if (!list || list.type !== "ol") { flush(); list = { type: "ol", items: [] }; }
      list.items.push(`<li>${esc(m[2])}</li>`);
      continue;
    }
    m = ln.match(JD_BULLET_RE);
    if (m) {
      if (!list || list.type !== "ul") { flush(); list = { type: "ul", items: [] }; }
      list.items.push(`<li>${esc(m[1])}</li>`);
      continue;
    }
    // 公共服务类来源(中国公共招聘网)把多个字段挤在一行,用 | 分隔:
    // 「职业分类:审计专业人员|招聘条件:…|招聘人数:18人|联系人:杨先生」
    // 整段显示读不动,这里拆成键值行。
    if ((ln.match(/[|｜]/g) || []).length >= 2) {
      flush();
      const parts = ln.split(/\s*[|｜]\s*/).map((s) => s.trim()).filter(Boolean);
      const rows = parts.map((p) => {
        const mm = p.match(/^([^:：]{2,12})\s*[:：]\s*(.+)$/);
        return mm
          ? `<div class="jd-kv"><b>${esc(mm[1])}</b><span>${esc(mm[2])}</span></div>`
          : `<div class="jd-kv"><b></b><span>${esc(p)}</span></div>`;
      });
      html.push(`<div class="jd-kvs">${rows.join("")}</div>`);
      continue;
    }
    flush();
    html.push(`<p class="jd-p">${esc(ln)}</p>`);
  }
  flush();

  // 裁完什么都不剩时不能输出空盒子:界面上就是一条大片空白(用户截图)。
  if (!html.length) {
    return '<p class="note">没有抓到岗位描述正文。在招聘页面上点开这个岗位,插件会自动补全。</p>';
  }
  return `${tags.length ? `<div class="jd-tags">${tags.map((t) => `<span class="tag gray">${esc(t)}</span>`).join("")}</div>` : ""}
    <div class="jd-body">${html.join("")}</div>`;
}

function jobCardHtml(m, j) {
  const scoreCls = m.score_display >= 75 ? "" : m.score_display >= 55 ? "mid" : "fail";
  const company = j ? (j.company_name || "用工方未填写") : "";
  const city = j ? (j.location && j.location.city) || "" : "";
  const salary = j ? fmtSalary(j.salary) : "";
  const source = j ? j.source_name || "" : "";
  const fresh = j ? fmtTime(j.last_seen_at || j.first_seen_at) : "";
  return `
    <div class="job-row">
      <div class="job-main">
        <div class="job-title-line">
          <strong>${esc(m.title)}</strong>
          ${j && j.career_track === "blue_collar" ? '<span class="tag yellow">技能岗位</span>' : ""}
          ${j && j.saved ? '<span class="tag green">已收藏</span>' : ""}
          ${m.risk_signals && m.risk_signals.length ? '<span class="tag red">风险提示</span>' : ""}
        </div>
        <div class="company-line">${[company, city, source].filter(Boolean).map(esc).join(" · ")}</div>
        <div class="job-meta">
          <span>${esc(salary)}</span>
          ${fresh ? `<span>更新 ${esc(fresh)}</span>` : ""}
          <span>${m.missing.length ? "短板: " + esc(m.missing[0]) : "硬条件与匹配维度均通过"}</span>
        </div>
      </div>
      <div class="job-side">
        <span class="match-pill ${scoreCls}">${m.score_display} 分</span>
        <button class="btn btn-secondary btn-sm" onclick="openJobDetail('${m.job_id}')">查看</button>
      </div>
    </div>`;
}

function bindNavLinks(root) {
  root.querySelectorAll("[data-nav]").forEach((el) => {
    el.addEventListener("click", () => renderPage(el.dataset.nav));
  });
}

/** 移动端「更多」导航浮层:列出被收起的页面,点击即跳转 */
function openMoreSheet() {
  const primary = new Set(["dashboard", "jobs", "resumes", "progress"]);
  const items = [...document.querySelectorAll('.sidebar .side-link[data-nav]')]
    .filter((b) => !primary.has(b.dataset.nav))
    .map((b) => ({ nav: b.dataset.nav, label: b.textContent.trim(), icon: (b.querySelector(".icon") || {}).textContent || "" }));
  openModal(`
    <div class="modal-head"><h3>更多功能</h3><button class="modal-close" onclick="closeModal()">×</button></div>
    <p class="note">手机屏幕放不下全部入口,这里收起了 ${items.length} 项。点一下即进入。</p>
    <div class="more-sheet">
      ${items.map((it) => `<button data-more="${esc(it.nav)}"><span class="icon">${esc(it.icon)}</span>${esc(it.label)}</button>`).join("")}
    </div>
    <div class="modal-actions"><button class="btn btn-secondary" onclick="closeModal()">关闭</button></div>`);
  document.querySelectorAll("[data-more]").forEach((b) => {
    b.onclick = () => { closeModal(); renderPage(b.dataset.more); };
  });
}

async function fetchMatches() {
  if (!state.currentProfileId) return [];
  // 匹配列表通过对岗位执行 match 获取(P0:搜索+匹配一体)
  const jobs = await api("GET", "/jobs?limit=50").catch(() => []);
  if (!jobs.length) return [];
  const results = await api("POST", "/jobs/match-batch", { career_profile_id: state.currentProfileId, job_ids: jobs.map((j) => j.id) }).catch(() => []);
  return results || [];
}

// ---------- 岗位发现 ----------
async function renderJobs() {
  const body = document.getElementById("pageBody");
  const sourceOpts = state.sources.map((s) => `<option value="${s.id}">${esc(s.name)}</option>`).join("");
  body.innerHTML = `
    <div class="card panel">
      <div class="filterbar">
        <input type="text" id="fKeyword" placeholder="搜索岗位、企业、技能..."/>
        <input type="text" id="fCity" placeholder="城市"/>
        <select id="fTrack"><option value="">全部类型</option><option value="white_collar">白领</option><option value="blue_collar">蓝领</option></select>
        <select id="fSource"><option value="">全部来源</option>${sourceOpts}</select>
        <select id="fSort"><option value="new">最新发现</option><option value="salary">薪资从高到低</option></select>
      </div>
      <div class="panel-head">
        <div class="tabs"><button class="tab active" id="tabAll">全部岗位</button><button class="tab" id="tabSaved">已收藏</button></div>
        <small id="jobCount">加载中…</small>
      </div>
      <div style="display:flex;gap:8px;margin-bottom:12px;flex-wrap:wrap">
        <button class="btn btn-primary btn-sm" id="fPaste">粘贴采集岗位</button>
        <button class="btn btn-secondary btn-sm" id="fSyncPublic">同步公开岗位</button>
        <button class="btn btn-quiet btn-sm" id="fImport">手动填写</button>
        <button class="btn btn-quiet btn-sm" id="fRunMatch">执行匹配</button>
        <span class="micro" style="margin-left:auto;align-self:center">在招聘页 Ctrl+A / Ctrl+C 后,回本页按 Ctrl+V 也可直接采集</span>
      </div>
      <div class="job-list" id="jobList"><p class="note">加载中…</p></div>
    </div>
  `;
  let showSavedOnly = false;
  let pageSize = 20;                     // 一次只渲染 20 行,85 条不再一次铺满 DOM
  window.loadMoreJobs = () => { pageSize += 20; load(); };
  const load = async () => {
    const kw = document.getElementById("fKeyword").value.trim();
    const city = document.getElementById("fCity").value.trim();
    const track = document.getElementById("fTrack").value;
    const source = document.getElementById("fSource").value;
    const sort = document.getElementById("fSort").value;
    let jobs = await api("GET", `/jobs?limit=100${kw ? `&keyword=${encodeURIComponent(kw)}` : ""}${city ? `&city=${encodeURIComponent(city)}` : ""}${track ? `&career_track=${track}` : ""}${source ? `&source_id=${source}` : ""}`).catch(() => []);
    if (showSavedOnly) jobs = jobs.filter((j) => j.saved);
    if (sort === "salary") jobs.sort((a, b) => (b.salary.min || 0) - (a.salary.min || 0));
    const box = document.getElementById("jobList");
    document.getElementById("jobCount").textContent = `找到 ${jobs.length} 个岗位`;
    if (!jobs.length) {
      const filtered = kw || city || track || source || showSavedOnly;
      if (filtered) {
        box.innerHTML = `<div class="empty-state">没有符合筛选条件的岗位。
          <div class="row-actions" style="justify-content:center;margin-top:10px">
            <button class="btn btn-secondary btn-sm" onclick="clearJobFilters()">清除筛选条件</button></div></div>`;
      } else {
        box.innerHTML = `<div class="empty-state">
          <strong style="font-size:13.5px">岗位库还是空的</strong>
          <div class="micro" style="margin-top:6px">两种方式,都不需要装任何东西:</div>
          <div class="row-actions" style="justify-content:center;margin-top:12px">
            <button class="btn btn-primary btn-sm" onclick="syncPublicJobs(this)">同步公开岗位(约 20-100 条)</button>
            <button class="btn btn-secondary btn-sm" onclick="openPasteModal()">粘贴一个岗位</button>
          </div>
          <div class="micro" style="margin-top:10px">公开岗位来自中国公共招聘网(官方公开信息);粘贴采集适用于 BOSS / 智联 / 鱼泡等你自己看到的页面。</div>
        </div>`;
      }
      return;
    }
    const shown = jobs.slice(0, pageSize);
  box.innerHTML = shown.map((j) => `
      <article class="job-row" onclick="openJobDetail('${j.id}')" style="cursor:pointer">
        <div class="job-main">
          <div class="job-title-line"><strong>${esc(j.title)}</strong><span class="source-tag">${esc(captureLabel(j))}</span>${j.saved ? '<span class="tag teal">已收藏</span>' : ""}${j.career_track === "blue_collar" ? '<span class="tag yellow">技能岗位</span>' : ""}</div>
          <div class="company-line">${esc(j.company_name || "用工方未填写")} · ${esc(j.location.city || "地点未填写")}</div>
          <div class="job-meta"><span>◷ ${fmtTime(j.first_seen_at)}</span><span>${esc(j.category_name || (j.career_track === "blue_collar" ? "技能型" : "专业型"))}</span></div>
        </div>
        <div class="job-side">
          <div class="job-salary">${esc(fmtSalary(j.salary))}</div>
          <span class="row-chevron" aria-hidden="true">›</span>
        </div>
      </article>`).join("") + (jobs.length > pageSize
    ? `<div class="row-actions" style="justify-content:center;margin-top:12px">
         <button class="btn btn-secondary btn-sm" onclick="loadMoreJobs()">显示更多(还有 ${jobs.length - pageSize} 条)</button>
       </div>`
    : "");
  };
  document.getElementById("fKeyword").addEventListener("keydown", (e) => { if (e.key === "Enter") load(); });
  document.getElementById("fCity").addEventListener("keydown", (e) => { if (e.key === "Enter") load(); });
  ["fTrack", "fSource", "fSort"].forEach((id) => document.getElementById(id).addEventListener("change", load));
  document.getElementById("tabAll").onclick = () => { showSavedOnly = false; document.getElementById("tabAll").classList.add("active"); document.getElementById("tabSaved").classList.remove("active"); load(); };
  document.getElementById("tabSaved").onclick = () => { showSavedOnly = true; document.getElementById("tabSaved").classList.add("active"); document.getElementById("tabAll").classList.remove("active"); load(); };
  document.getElementById("fImport").onclick = openImportModal;
  document.getElementById("fPaste").onclick = () => openPasteModal();
  document.getElementById("fSyncPublic").onclick = (e) => syncPublicJobs(e.currentTarget);
  document.getElementById("fRunMatch").onclick = async () => {
    if (!state.currentProfileId) {
      toast("先上传简历,系统会自动建立求职档案");
      return renderPage("resumes");
    }
    toast("匹配任务执行中…");
    const jobs = await api("GET", "/jobs?limit=50").catch(() => []);
    await api("POST", "/jobs/match-batch", { career_profile_id: state.currentProfileId, job_ids: jobs.map((j) => j.id) }).catch((e) => toast(e.message));
    toast("匹配完成");
    renderPage("jobs");
  };
  await load();
}

function openImportModal() {
  openModal(`
    <div class="modal-head"><h3>手动导入岗位</h3><button class="modal-close" onclick="closeModal()">×</button></div>
    <p class="note">粘贴你在平台上看到的岗位信息(或手动填写)。系统会解析、标准化、去重,并对当前画像立即匹配。导入即声明:内容来自你本人主动提供。</p>
    <div class="field"><label>岗位文本(推荐直接粘贴招聘内容)</label><textarea id="impText" placeholder="岗位:AI产品经理;公司:某某科技;地点:深圳;薪资:18K-28K;要求:…&#10;蓝领示例:岗位:电工;地点:东莞工地;薪资:350-450元/天;工期3个月;包吃包住,按月结算;要求低压电工证"></textarea></div>
    <div class="field"><label>来源链接(可选,仅 http/https)</label><input type="text" id="impUrl" placeholder="https://…"/></div>
    <label class="checkline" style="display:flex"><input type="checkbox" id="impAttest"/> 我确认以上内容是我本人主动提供并有权处理</label>
    <div class="modal-actions"><button class="btn btn-secondary" onclick="closeModal()">取消</button><button class="btn btn-primary" id="impSave">导入并匹配</button></div>
  `);
  document.getElementById("impSave").onclick = async () => {
    try {
      if (!document.getElementById("impAttest").checked) throw new Error("请先勾选来源确认");
      const payload = {
        input_text: document.getElementById("impText").value,
        source_url: document.getElementById("impUrl").value.trim() || null,
        user_attested_source: true,
        career_profile_id: state.currentProfileId,
      };
      if (!payload.input_text.trim()) throw new Error("请粘贴岗位文本");
      const r = await api("POST", "/jobs/import", payload);
      closeModal();
      toast(r.status === "normalizing" ? "导入成功,正在匹配" : `已存在相似岗位(${r.status});变更: ${(r.changes || []).join(", ") || "无"}`);
      renderPage("jobs");
    } catch (e) { toast(e.message); }
  };
}

window.openJobDetail = async function (jobId) {
  const j = await api("GET", `/jobs/${jobId}`).catch((e) => { toast(e.message); return null; });
  if (!j) return;
  let matchHtml = '<p class="note">尚无匹配记录。点击下方"计算匹配"。</p>';
  const srcInfo = state.sources.find((s) => s.id === j.source_id);
  openModal(`
    <div class="modal-head"><h3>${esc(j.title)}</h3><button class="modal-close" onclick="closeModal()">×</button></div>
    <div class="job-meta" style="margin-bottom:10px">
      <span>${esc(j.company_name || "用工方未填写")}</span><span>${esc(j.location.city || "地点未填写")}</span>
      <span>${esc(fmtSalary(j.salary))}</span><span>${j.employment_type === "full_time" ? "全职" : esc(j.employment_type)}</span>
    </div>
    ${(() => {
      // 公司/招聘者元信息从岗位描述里摘出来了,这里单独用标签展示,
      // 不再混在职责正文里。
      const cm = (j.requirements && j.requirements.company_meta) || {};
      const tags = [
        cm.industry ? `行业 ${cm.industry}` : "",
        cm.scale ? `规模 ${cm.scale}` : "",
        cm.experience ? `经验 ${cm.experience}` : "",
        cm.degree ? `学历 ${cm.degree}` : "",
        cm.recruiter ? `招聘者 ${cm.recruiter}` : "",
        cm.reporter || "",
      ].filter(Boolean);
      return tags.length
        ? `<div class="job-tags">${tags.map((t) => `<span class="tag gray">${esc(t)}</span>`).join("")}</div>`
        : "";
    })()}
    ${j.blue_collar_terms ? `<div class="callout ok" style="margin-bottom:var(--s3)"><strong>蓝领条件</strong><div class="note" style="margin-top:4px">
      ${j.blue_collar_terms.duration ? "工期: " + esc(j.blue_collar_terms.duration) + "<br/>" : ""}
      ${j.blue_collar_terms.accommodation ? "食宿: " + esc(j.blue_collar_terms.accommodation) + "<br/>" : ""}
      ${j.blue_collar_terms.settlement ? "结算: " + esc(j.blue_collar_terms.settlement) + "<br/>" : ""}
      ${j.blue_collar_terms.required_certificates ? "证书要求: " + esc(j.blue_collar_terms.required_certificates.join(", ")) : ""}
    </div></div>` : ""}
    <div class="card panel" id="kwBox" style="margin-bottom:var(--s3)">
      <div class="panel-head"><h3>关键词覆盖</h3><span class="micro">投递前先看差哪几个词</span></div>
      <p class="note">加载中…</p>
    </div>
    <div class="jd-box">
      <strong class="jd-label">岗位描述</strong>
      ${renderJdHtml(j.description_text)}
    </div>
    <div class="list-row"><span class="note">来源</span><span>${esc(srcInfo ? srcInfo.name : "未知")} · ${esc(captureLabel(j))} · 首次发现 ${fmtTime(j.first_seen_at)} · 最后核验 ${fmtTime(j.last_verified_at)}</span></div>
    ${j.source_url ? `<div class="list-row"><span class="note">原始链接</span><a class="text-link" href="${esc(j.source_url)}" target="_blank" rel="noopener noreferrer">打开来源 ↗</a></div>` : ""}
    <div id="matchBox" style="margin-top:var(--s3)">${matchHtml}</div>
    ${j.versions && j.versions.length ? `<div class="list-row"><span class="note">变更历史</span><span>${j.versions.map((v) => `v${v.version_no}: ${esc(v.change_summary || "")}`).join("<br/>")}</span></div>` : ""}
    <div class="modal-actions" style="justify-content:flex-start;flex-wrap:wrap">
      <button class="btn btn-primary btn-sm" id="doMatch">计算匹配</button>
      <button class="btn btn-secondary btn-sm" id="doSave">${j.saved ? "取消收藏" : "收藏"}</button>
      <button class="btn btn-secondary btn-sm" id="doResume">为这个岗位准备简历</button>
      <button class="btn btn-secondary btn-sm" id="doApply">加入求职进度</button>
      <button class="btn btn-danger btn-sm" id="doExpire">标记失效</button>
    </div>
  `);
  document.getElementById("doMatch").onclick = async () => {
    if (!state.currentProfileId) { toast("请先创建求职画像"); return; }
    try {
      const r = await api("POST", `/jobs/${jobId}/match`, { career_profile_id: state.currentProfileId });
      const full = await api("GET", `/job-matches/${r.match_id}`);
      renderMatchBox(full);
    } catch (e) { toast(e.message); }
  };
  document.getElementById("doSave").onclick = async (e) => {
    const saved = e.target.textContent.includes("收藏") && !e.target.textContent.includes("取消");
    await api("POST", `/jobs/${jobId}/save`, { saved: saved === true || e.target.textContent === "收藏" });
    toast(e.target.textContent === "收藏" ? "已收藏" : "已取消收藏");
    closeModal(); renderPage("jobs");
  };
  // 「为这个岗位准备简历」:推广页承诺的"准备简历"这一步 ——
  // 从岗位详情直接生成针对性草稿,不用先跑去工坊挑事实。
  document.getElementById("doResume").onclick = async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true; btn.textContent = "生成中…";
    try {
      await prepareResumeForJob(jobId);
    } finally {
      btn.disabled = false; btn.textContent = "为这个岗位准备简历";
    }
  };
  document.getElementById("doApply").onclick = async () => {
    try {
      await api("POST", "/applications", { job_id: jobId, status: "saved" });
      closeModal(); toast("已加入求职进度(待评估)"); renderPage("progress");
    } catch (e) { toast(e.message); }
  };
  api("GET", `/jobs/${jobId}/keywords`).then((kw) => {
    const box = document.getElementById("kwBox");
    if (!box) return;
    if (!kw || !kw.total) {
      box.innerHTML = `<div class="panel-head"><h3>关键词覆盖</h3></div>
        <p class="note">${esc((kw && kw.note) || "无法比对关键词")}</p>`;
      return;
    }
    box.innerHTML = `
      <div class="panel-head"><h3>关键词覆盖</h3>
        <span class="micro">${kw.coverage_pct}% · 岗位提到 ${kw.total} 个技能关键词</span></div>
      <div class="kw-grid">
        ${(kw.covered || []).map((x) => `<span class="tag green">${esc(x)}</span>`).join("")}
        ${(kw.missing || []).map((x) => `<span class="tag amber">缺 ${esc(x)}</span>`).join("")}
      </div>
      <p class="note" style="margin-top:8px">${esc(kw.note || "")}</p>`;
  }).catch(() => {});

  document.getElementById("doExpire").onclick = async () => {
    await api("POST", `/jobs/${jobId}/status`, { status: "expired" });
    closeModal(); toast("已标记失效;不会再作为新岗位通知"); renderPage("jobs");
  };
  // 若已有匹配结果,尝试展示
  try {
    const r = await api("POST", `/jobs/${jobId}/match`, { career_profile_id: state.currentProfileId });
    if (r && r.match_id) { const full = await api("GET", `/job-matches/${r.match_id}`); renderMatchBox(full); }
  } catch {}
};

function renderMatchBox(full) {
  const box = document.getElementById("matchBox");
  if (!box || !full) return;
  const hard = full.hard_filter_results || [];
  const dims = full.dimension_scores || {};
  const allHardPass = hard.every((h) => h.passed);
  const band = allHardPass ? (full.score >= 75 ? "" : full.score >= 55 ? "mid" : "fail") : "fail";
  const dimNames = {
    skills: "技能", experience: "经验", responsibilities: "职责", salary: "薪酬",
    location: "地点", industry: "行业", trade_skill: "工种技能", salary_settlement: "薪资结算",
    location_commute: "地点通勤", schedule_duration: "工期班次", certificates: "证书",
    accommodation: "食宿", employer_trust: "用工方信息",
  };
  const dimRow = (k, v) => {
    const pct = Math.round((v || 0) * 100);
    const cls = pct >= 70 ? "" : pct >= 45 ? "mid" : "low";
    return `<div class="dim">
      <span class="dim-label">${esc(dimNames[k] || k)}</span>
      <span class="dim-meter"><span class="${cls}" style="width:${pct}%"></span></span>
      <span class="dim-value">${pct}</span>
    </div>`;
  };
  box.innerHTML = `
    <div class="card panel">
      <div class="panel-head">
        <h3>匹配解释</h3>
        <span class="score-pill ${band}">${full.score} 分</span>
      </div>
      <div class="micro">置信度 ${(full.confidence * 100).toFixed(0)}% · 规则 ${esc(full.ruleset_version)}${full.feedback ? ` · 已反馈 ${esc(full.feedback)}` : ""}</div>

      <div class="block-title">硬条件</div>
      ${hard.length ? `<div class="point-list">${hard.map((h) => `
        <div class="point ${h.passed ? "" : "danger"}">
          <span class="mark">${h.passed ? "✓" : "✕"}</span>
          <span><b>${esc(h.rule)}</b> · ${esc(h.reason || "")}</span>
        </div>`).join("")}</div>` : '<div class="note">未设置硬性条件</div>'}

      ${Object.keys(dims).length ? `
      <div class="block-title">维度得分</div>
      <div class="dim-grid">${Object.entries(dims).map(([k, v]) => dimRow(k, v)).join("")}</div>` : ""}

      ${(full.matched_evidence || []).length ? `
      <div class="block-title">匹配证据</div>
      <div class="point-list">${full.matched_evidence.map((e) => `
        <div class="point"><span class="mark">·</span><span><b>${esc(e.profile_evidence || "—")}</b> ${esc(e.reason || "")}</span></div>`).join("")}</div>` : ""}

      ${(full.missing_requirements || []).length ? `
      <div class="block-title">短板与缺失</div>
      <div class="point-list">${full.missing_requirements.map((m) => `
        <div class="point warn"><span class="mark">!</span><span>${esc(m)}</span></div>`).join("")}</div>` : ""}

      ${(full.risk_signals || []).length ? `
      <div class="block-title">风险提示(基于原文规则,非定性判断)</div>
      <div class="point-list">${full.risk_signals.map((r) => `
        <div class="point danger"><span class="mark">⚠</span><span>${esc(r.signal)}<br/><span class="micro">${esc(r.basis || "")}</span></span></div>`).join("")}</div>` : ""}

      ${full.notice ? `<div class="micro" style="margin-top:var(--s3)">${esc(full.notice)}</div>` : ""}
      <div class="row-actions" style="margin-top:var(--s3)">
        <button class="btn btn-quiet btn-sm" onclick="matchFeedback('${full.id}','like')">有用</button>
        <button class="btn btn-quiet btn-sm" onclick="matchFeedback('${full.id}','not_relevant')">不相关</button>
        <button class="btn btn-quiet btn-sm" onclick="matchFeedback('${full.id}','wrong_info')">信息有误</button>
      </div>
    </div>`;
}

window.matchFeedback = async function (matchId, feedback) {
  try {
    await api("POST", `/job-matches/${matchId}/feedback`, { feedback });
    toast("反馈已记录,将影响后续排序");
  } catch (e) { toast(e.message); }
};

// ---------- 简历中心(原型结构) ----------
async function renderResumes() {
  const body = document.getElementById("pageBody");
  const resumes = await api("GET", "/resumes").catch(() => []);
  // 直接展示最近一份「可用」简历(用户要的是个人主页式卡片,不是点开才看得到)
  const primary = resumes.find((r) => r.parse_status === "parsed" || r.parse_status === "needs_review") || resumes[0];
  body.innerHTML = `
    ${primary ? `<section class="card panel resume-card" style="margin-bottom:var(--s4)">
      <div class="panel-head"><h3>我的简历</h3><span class="tag gray">${esc(primary.name)}</span></div>
      ${resumeCardHtml(primary.fields || {})}
      <div class="resume-foot">
        ${primary.confidence_summary != null ? `解析平均置信度 ${Math.round(primary.confidence_summary * 100)}%` : "解析置信度未计算"}
        ${(primary.needs_review_keys || []).length ? ` · ${(primary.needs_review_keys || []).length} 项待确认` : ""}
        · 手机号/邮箱默认遮蔽
        ${primary.parse_status === "needs_review" ? '<span class="tag yellow">部分字段待确认</span>' : ""}
        <button class="btn btn-quiet btn-sm" style="margin-left:auto" onclick="resumeDetail('${primary.version_id}')">逐字段核对 ↗</button>
      </div>
    </section>` : ""}
    <div class="two-col">
      <section class="card panel">
        <div class="panel-head"><h3>上传简历</h3><span class="tag teal">PDF · DOCX · TXT</span></div>
        <input type="file" id="resumeFile" accept=".pdf,.docx,.txt"/>
        <div class="field"><label>名称</label><input type="text" id="resumeName" placeholder="例如:主简历-2026"/></div>
        <div class="field"><label>职业类型</label><select id="resumeType"><option value="white_collar">白领</option><option value="blue_collar">蓝领</option></select></div>
        <button class="btn btn-primary btn-sm" id="resumeUpload">↑ 上传并解析</button>
        <p class="note" style="margin-top:10px">支持 PDF/DOCX/TXT,≤20MB。扫描件与低置信度字段进入"待确认";文件保存在本机私有目录,数据库只存哈希与相对路径。</p>
      </section>
      <section class="card panel">
        <div class="panel-head"><h3>简历版本(${resumes.length})</h3></div>
        ${resumes.length ? resumes.map((r) => `
          <div class="job-row">
            <div class="job-main">
              <div class="job-title-line"><strong>${esc(r.name)}</strong>
                ${r.parse_status === "parsed" ? '<span class="tag green">已解析</span>' : r.parse_status === "needs_review" ? `<span class="tag yellow">待确认 ${(r.needs_review_keys || []).length} 项</span>` : r.parse_status === "failed" ? '<span class="tag red">解析失败</span>' : '<span class="tag gray">排队中</span>'}</div>
              <div class="company-line">${r.confidence_summary != null ? `平均置信度 ${(r.confidence_summary * 100).toFixed(0)}% · ` : ""}${esc([
                  ((r.fields || {}).target_role || {}).value,
                  ((r.fields || {}).expected_city || {}).value,
                ].filter(Boolean).join(" · ") || "意向/城市未识别")} · 经历 ${Array.isArray(((r.fields || {}).experience || {}).value) ? (((r.fields || {}).experience || {}).value || []).length : 0} 段</div>
            </div>
            <div class="row-actions">
              <button class="btn btn-secondary btn-sm" data-resume-view onclick="resumeDetail('${r.version_id}')">核对字段</button>
              <button class="btn btn-quiet btn-sm" onclick="deleteResume('${r.id}', '${esc(r.name)}')">删除</button>
            </div>
          </div>`).join("") : '<div class="empty-state">暂无简历。上传后 AI 解析字段并标注置信度。</div>'}
        <p class="note">确认后的字段会成为匹配依据;手机号/邮箱默认遮蔽展示。</p>
      </section>
    </div>`;
  document.getElementById("resumeUpload").onclick = async () => {
    const f = document.getElementById("resumeFile").files[0];
    if (!f) { toast("请选择文件"); return; }
    const fd = new FormData();
    fd.append("file", f);
    fd.append("name", document.getElementById("resumeName").value || f.name);
    fd.append("profile_type", document.getElementById("resumeType").value);
    const res = await fetch(API + "/resumes", { method: "POST", body: fd });
    if (!res.ok) { const d = await res.json().catch(() => ({})); toast(d.message || d.detail || "上传失败"); return; }
    toast("已上传,解析任务执行中");
    setTimeout(() => renderPage("resumes"), 2500);
  };
}
const RESUME_FIELD_LABELS = {
  name: "姓名", phone: "手机号", email: "邮箱", education: "学历",
  skills: "技能", certificates: "证书", experience: "经历",
  target_role: "求职意向",
  expected_city: "期望城市", expected_salary: "期望薪资",
};

// ---------- 个人主页式简历卡片 ----------
// 用户 2026-12-14:"我需要的是类似于一个个人主页的 html 渲染后直接展示个人信息的简历卡片"。
// 之前是"字段表格",读起来像数据库视图,不像一份简历。这里按简历本身的信息层级排:
// 姓名/意向 → 城市·学历·薪资 → 技能标签 → 时间线经历 → 证书 → 页脚(置信度与待确认)。
const RESUME_KIND_LABEL = {
  work: "工作经历", internship: "实习经历", project: "项目经历",
  campus: "校园经历", education: "教育经历",
};

function resumeCardHtml(fields) {
  const val = (k) => (fields[k] || {}).value;
  const arr = (k) => {
    const x = val(k);
    if (Array.isArray(x)) return x.filter(Boolean);
    return x ? [x] : [];
  };
  const name = String(val("name") || "").trim() || "未识别姓名";
  const role = String(val("target_role") || "").trim();
  const city = String(val("expected_city") || "").trim();
  const edu = String(val("education") || "").trim();
  const salary = String(val("expected_salary") || "").trim();
  const skills = arr("skills").filter((s) => typeof s === "string");
  const certs = arr("certificates").filter((s) => typeof s === "string");
  // 经历:老数据可能把多段经历存成一整段字符串(解析器/修正框的历史遗留),
  // 直接按数组渲染就只剩"1 段",看起来像被折叠没了。
  // 这里把字符串按时间段起点拆成多段,保证每段经历都能看到。
  const exp = (() => {
    const out = [];
    for (const e of arr("experience")) {
      if (e && typeof e === "object") { out.push(e); continue; }
      const parts = String(e || "")
        .split(/\s*(?=(?:19|20)\d{2}\s*[.\/-]\s*\d{1,2}\s*月?)/)
        .map((s) => s.trim())
        .filter(Boolean);
      if (parts.length > 1) parts.forEach((p) => out.push({ details: [p] }));
      else if (String(e || "").trim()) out.push({ details: [String(e).trim()] });
    }
    return out;
  })();

  const metas = [city, edu, salary ? `期望 ${salary}` : ""].filter(Boolean);
  const initials = name.slice(0, 1);

  // 按 kind 分组,顺序固定;未知 kind 归到工作经历
  const order = ["work", "internship", "project", "campus", "education"];
  const groups = {};
  for (const e of exp) {
    const kind = (e && typeof e === "object" && e.kind) || "work";
    (groups[order.includes(kind) ? kind : "work"] = groups[order.includes(kind) ? kind : "work"] || []).push(e);
  }

  const entryHtml = (e) => {
    const head = (e && typeof e === "object") ? e : { details: [String(e)] };
    const title = [head.org, head.role].filter(Boolean).join(" · ");
    const details = Array.isArray(head.details) ? head.details.filter(Boolean) : [];
    return `<div class="resume-entry">
        ${title || head.period ? `<div class="resume-entry-head">
          ${title ? `<b>${esc(title)}</b>` : ""}
          ${head.period ? `<span>${esc(head.period)}</span>` : ""}
        </div>` : ""}
        ${details.length ? `<ul>${details.map((d) => `<li>${esc(d)}</li>`).join("")}</ul>` : ""}
      </div>`;
  };

  return `
    <div class="resume-hero">
      <div class="resume-avatar" aria-hidden="true">${esc(initials)}</div>
      <div class="resume-hero-main">
        <h2>${esc(name)}</h2>
        ${role ? `<div class="role">${esc(role)}</div>` : ""}
        <div class="metas">${metas.map((m) => `<span class="tag gray">${esc(m)}</span>`).join("")}</div>
      </div>
    </div>
    ${skills.length ? `<div class="resume-section"><h3>技能</h3>
      <div class="resume-skill-grid">${skills.slice(0, 30).map((s) => `<span class="tag">${esc(s)}</span>`).join("")}</div></div>` : ""}
    ${order.filter((k) => groups[k] && groups[k].length).map((k) => `
      <div class="resume-section"><h3>${RESUME_KIND_LABEL[k]}</h3>
        <div class="resume-timeline">${groups[k].map(entryHtml).join("")}</div>
      </div>`).join("")}
    ${certs.length ? `<div class="resume-section"><h3>证书</h3>
      <div class="resume-skill-grid">${certs.map((c) => `<span class="tag gray">${esc(c)}</span>`).join("")}</div></div>` : ""}
  `;
}

window.resumeDetail = async function (versionId) {
  const resumes = await api("GET", "/resumes").catch(() => []);
  const r = resumes.find((x) => x.version_id === versionId);
  if (!r) { toast("未找到"); return; }
  const fields = r.fields || {};
  const review = r.needs_review_keys || [];
  openModal(`
    <div class="modal-head"><h3>简历</h3><button class="modal-close" onclick="closeModal()">×</button></div>
    <div class="resume-card">
      ${resumeCardHtml(fields)}
      <div class="resume-foot">
        ${r.confidence_summary != null ? `解析平均置信度 ${Math.round(r.confidence_summary * 100)}%` : "解析置信度未计算"}
        ${review.length ? ` · ${review.length} 项待确认` : ""}
        · 手机号/邮箱默认遮蔽
        ${r.parse_status === "needs_review" ? '<span class="tag yellow">部分字段待确认</span>' : ""}
      </div>
    </div>
    <details class="resume-raw">
      <summary>逐字段核对与修正(${Object.keys(fields).length} 个字段)</summary>
      <p class="note" style="margin-top:8px">这里是解析原始结果。修正后会立即用于匹配;确认前的字段仍按"待确认"处理。</p>
      ${Object.entries(fields).map(([k, v]) => `
        <div class="list-row">
          <div style="min-width:0">
            <strong>${esc(RESUME_FIELD_LABELS[k] || k)}</strong>
            <div class="note" style="white-space:pre-line">${esc(fieldValueText(v.value))}
              ${v.masked ? '<span class="tag gray">已遮蔽</span>' : ""} · 置信度 ${((v.confidence ?? 0) * 100).toFixed(0)}%
              ${v.review_status === "needs_review" ? '<span class="tag tag-amber">待确认</span>' : '<span class="tag tag-teal">已确认</span>'}</div>
            <div class="note">证据: ${esc(v.evidence_ref || "")}</div>
          </div>
          <button class="btn btn-secondary btn-sm" onclick="editField('${r.id}','${versionId}','${esc(k)}')">修正</button>
        </div>`).join("")}
    </details>
    <div class="modal-actions"><button class="btn btn-secondary" onclick="closeModal()">关闭</button></div>
  `);
};
/** 修正单个解析字段:按需取明文,用应用内弹窗(不再用浏览器原生 prompt) */
// 结构化字段(如经历条目)转人话。此前 editField 用 join(", ") 预填,
// 对象数组变成 "[object Object], [object Object]…",用户保存后这串垃圾被写进库。
function fieldValueText(value) {
  if (value == null) return "";
  if (!Array.isArray(value)) {
    if (typeof value === "object") return JSON.stringify(value);
    // 纯文本兜底：此前 [object Object] 的 bug 让结构化经历被当成字符串存回库，
    // 多段经历粘成一整行（实测出现 "2025.05 - 至今中国铁塔视联平台…"）。
    // 这里按时间段起点断行，至少让页面可读；要恢复结构需重新解析简历。
    return String(value)
      .replace(/\s*(?=(?:19|20)\d{2}\s*[.\/-]\s*\d{1,2}\s*月?\s*[-–—~至到]+\s*(?:至今|今|(?:19|20)\d{2}))/g, "\n")
      .replace(/\n{2,}/g, "\n").trim();
  }
  return value.map((x) => {
    if (x && typeof x === "object") {
      const head = [x.org, x.role, x.period].filter(Boolean).join(" · ");
      const body = Array.isArray(x.details) ? x.details.join("；") : (x.content || "");
      return head || body || JSON.stringify(x);
    }
    return String(x);
  }).join("\n");
}

window.deleteResume = function (resumeId, name) {
  openModal(`
    <div class="modal-head"><h3>删除简历</h3><button class="modal-close" onclick="closeModal()">×</button></div>
    <p class="note">将删除「<strong>${esc(name)}</strong>」及其全部解析版本与磁盘文件。
      <strong>已确认的职业事实会保留</strong>，不会随简历消失。</p>
    <p class="note text-danger">此操作不可撤销。</p>
    <div class="modal-actions"><button class="btn btn-secondary" onclick="closeModal()">取消</button>
      <button class="btn btn-danger" id="drOk">确认删除</button></div>`);
  document.getElementById("drOk").onclick = async () => {
    try {
      const r = await api("DELETE", `/resumes/${resumeId}`);
      closeModal();
      toast(`已删除（${r.versions} 个版本，${r.files_removed} 个文件）`);
      renderPage("resumes");
    } catch (e) { toast(e.message); }
  };
};

window.editField = async function (resumeId, versionId, key) {
  const label = RESUME_FIELD_LABELS[key] || key;
  // 结构化字段(经历/教育/项目)不能在这里当自由文本改:
  // 之前用单行 input 预填 fieldValueText,点一次确认就把 10 段结构化经历
  // 压回成一串文本存进去,简历随之"缩成简略"。这里只允许确认,保住结构。
  const STRUCTURED = ["experience", "education_list", "projects", "internships"];
  let current = "";
  let original = null;
  try {
    const f = await api("GET", `/resumes/${resumeId}/versions/${versionId}/fields/${encodeURIComponent(key)}`);
    original = f.value;
    current = fieldValueText(f.value);
  } catch (e) { toast(e.message); return; }
  openModal(`
    <div class="modal-head"><h3>修正「${esc(label)}」</h3><button class="modal-close" onclick="closeModal()">×</button></div>
    <div class="field"><label for="efValue">${esc(label)}</label>
      ${STRUCTURED.includes(key)
        ? `<textarea id="efValue" rows="10" readonly style="min-height:200px">${esc(current)}</textarea>`
        : `<input type="text" id="efValue" value="${esc(current)}"
             placeholder="${["skills", "certificates"].includes(key) ? "逗号分隔,例如:Python, SQL" : ""}"/>`}</div>
    <p class="note">${STRUCTURED.includes(key)
      ? "这是结构化条目,这里只做确认不改写(直接保存会把多条经历压成一段)。要改内容请用下方列表里的「改一改」。"
      : (["skills", "certificates"].includes(key) ? "多个值用逗号分隔。" : "确认后该字段标记为已确认,置信度置为 100%。")}</p>
    <div class="modal-actions"><button class="btn btn-secondary" onclick="closeModal()">取消</button>
      <button class="btn btn-primary" id="efSave">确认修正</button></div>`);
  document.getElementById("efSave").onclick = async () => {
    const el = document.getElementById("efValue");
    const text = el.value;
    let value;
    if (STRUCTURED.includes(key) || text === current) {
      value = original;          // 结构化字段 / 未修改:原样回写,绝不用扁平文本覆盖
    } else if (["skills", "certificates"].includes(key)) {
      value = text.split(/[,，、;；]/).map((x) => x.trim()).filter(Boolean);
    } else {
      value = text;
    }
    try {
      await api("PATCH", `/resumes/${resumeId}/versions/${versionId}`, { field_key: key, value });
      closeModal(); toast("已确认"); renderPage("resumes");
    } catch (e) { toast(e.message); }
  };
};

// ---------- 求职进度 ----------
const KANBAN_COLS = [
  { key: "saved", label: "已收藏/待评估", next: "preparing" },
  { key: "preparing", label: "准备投递", next: "applied" },
  { key: "applied", label: "已投递", next: "viewed" },
  { key: "contacting", label: "沟通中", next: "interview_scheduled" },
  { key: "interview", label: "面试/Offer/结果", next: null },
];
async function renderProgress() {
  const body = document.getElementById("pageBody");
  const apps = await api("GET", "/applications").catch(() => []);
  if (!apps.length) {
    // 新用户看到 5 个"暂无记录"的列是纯噪声:给一个明确的下一步。
    body.innerHTML = `
      <div class="card panel" style="text-align:center;padding:38px 20px">
        <p style="font-size:15px;font-weight:800;color:var(--content);margin-bottom:8px">还没有开始投递</p>
        <p class="note" style="margin:0 auto 16px;max-width:46ch">在「岗位发现」里挑一个匹配度高的岗位,
          点「加入求职进度」,它就会出现在这里。之后每推进一步(准备投递 / 已投递 / 面试),
          都由你确认,系统不会替你改状态。</p>
        <button class="btn btn-primary btn-sm" onclick="renderPage('jobs')">去看匹配度高的岗位</button>
      </div>
      <div class="notice-box">投递记录关联岗位与简历版本;系统不会把"点击原平台链接"误记为"已投递"——状态变更需要你确认。</div>`;
    return;
  }
  const colOf = (a) => ["interview_scheduled", "interview_done", "offer", "rejected", "closed"].includes(a.status) ? "interview" : a.status === "viewed" ? "contacting" : a.status;
  body.innerHTML = `
    <div class="kanban">
      ${KANBAN_COLS.map((c) => `
        <div class="kanban-col">
          <div class="kanban-title"><span>${c.label}</span><span class="muted">${apps.filter((a) => colOf(a) === c.key).length}</span></div>
          ${apps.filter((a) => colOf(a) === c.key).map((a) => `
            <div class="kanban-item">
              <strong>${esc(a.job.title)}</strong>
              <small>${esc(a.job.company_name || "")} · ${a.applied_at ? "投递 " + fmtTime(a.applied_at) : "未投递"}</small>
              <small>${a.status === "interview_scheduled" ? "面试安排" : a.status === "interview_done" ? "面试完成" : a.status === "offer" ? "Offer" : a.status === "rejected" ? "未通过" : a.status === "closed" ? "已关闭" : { saved: "待评估", preparing: "准备中", applied: "已投递", viewed: "已查看", contacting: "沟通中" }[a.status] || esc(a.status)}</small>
              ${c.next ? `<button class="btn btn-quiet btn-sm" style="margin-top:7px" onclick="advanceApp('${a.id}','${c.next}')" ${c.next === "applied" ? 'title="需要你确认已投递"' : ""}>${c.next === "applied" ? "确认已投递" : c.next === "viewed" ? "标记已查看" : c.next === "interview_scheduled" ? "安排面试" : "准备投递"}</button>` : ""}
            </div>`).join("") || '<div class="empty-state" style="padding:25px 8px">暂无记录</div>'}
        </div>`).join("")}
    </div>
    <div class="notice-box">投递记录关联岗位与简历版本;系统不会把"点击原平台链接"误记为"已投递"——状态变更需要你确认。</div>`;
}
window.advanceApp = async function (id, next) {
  try {
    await api("PATCH", `/applications/${id}`, { status: next, user_attested_applied: next === "applied" });
    toast(next === "applied" ? "已确认投递(用户确认)" : "状态已更新");
    renderPage("progress");
  } catch (e) { toast(e.message); }
};

// ---------- 数据连接(原型结构:source-card-grid + notice-box) ----------
async function renderSources() {
  const body = document.getElementById("pageBody");
  const [sources, conns, browser] = await Promise.all([
    api("GET", "/sources").catch(() => []),
    api("GET", "/source-connections").catch(() => []),
    api("GET", "/browser/status").catch(() => ({ running: false })),
  ]);
  const sourceCard = (letter, name, desc, kind, statusText, tone) => `
    <article class="source-card">
      <div class="source-card-head">
        <div class="source-logo ${tone}">${letter}</div>
        <div><strong>${esc(name)}</strong><small>${kind}</small></div>
        <span class="source-tag">${statusText}</span>
      </div>
      <p class="note">${desc}</p>
      <div class="source-card-foot">
        ${statusText.includes("手动") || statusText.includes("同步") ? `<button class="btn btn-secondary btn-sm" onclick="connectSource('${sources.find((s) => s.name === name)?.code || ""}')">启用导入</button>` : ""}
      </div>
    </article>`;
  body.innerHTML = `
    <div class="notice-box"><strong>安全提示:</strong>JobPilot 不提供第三方 Cookie/密码粘贴入口。Python CDP 只是浏览器控制技术;每个平台的读取、后台监测、消息和投递权限都需要独立核验。未授权时请使用手动导入。</div>
    <div class="source-card-grid">
      ${sourceCard("中", "中国公共招聘网", "人社部就业促进司主办的专项网站。官方公开列表数据可手动同步(频率受限),授权依据随每条岗位保存。", "官方来源", "可同步", "green")}
      ${sourceCard("智", "智联招聘", "平台 API / 自动化读取权限需单独确认。当前支持手动导入和来源标注。", "商业平台", "手动导入", "")}
      ${sourceCard("B", "BOSS直聘", "平台 API / 浏览器辅助能力需单独确认。用户 Cookie 不上传、不存储。", "商业平台", "手动导入", "")}
      ${sourceCard("鱼", "鱼泡直聘", "需按普通招聘服务与 AI 服务分别核验数据使用规则。当前不读取平台页面。", "商业平台", "手动导入", "orange")}
    </div>
    <div class="card panel" style="margin-top:16px">
      <div class="panel-head">
        <h3>中国公共招聘网 · 公开数据同步</h3>
        <span class="tag teal">真实数据通道</span>
      </div>
      <div class="note" style="margin-bottom:10px">直接读取官方公开列表(无登录、无 Cookie、频率受限、手动触发);同步后自动对当前画像执行匹配。</div>
      <div class="career-filter">
        <input type="text" id="mohrssKeyword" placeholder="关键词(可选,如:电工)"/>
        <input type="text" id="mohrssArea" placeholder="地区(可选,如:广东)"/>
        <select id="mohrssPages"><option value="2">2 页/约40条</option><option value="5">5 页/约100条</option><option value="10">10 页/约200条</option></select>
        <button class="btn btn-primary btn-sm" id="mohrssSync">同步真实岗位</button>
      </div>
      <div id="mohrssResult"></div>
      <p class="note">合规说明:公开公共服务信息用于个人求职辅助;页间休眠 1.5 秒,不做批量抓取,不绕过任何技术措施。</p>
    </div>
    <div class="card panel" id="extensionCard" style="margin-top:var(--s4)">
      <div class="panel-head">
        <h3>浏览器插件(推荐)</h3>
        <span class="tag green">在你自己的浏览器里运行</span>
      </div>
      <p class="note" style="line-height:1.8">插件跑在你已登录的浏览器里,看到的就是真实页面 ——
        不需要无头浏览器、不伪造任何环境、不读取 Cookie。你在岗位页点一下,内容就进本岗位库。</p>
      <div class="row-actions" style="margin-top:var(--s3)">
        <a class="btn btn-primary btn-sm" href="/api/v1/extension/download" download>下载插件(zip)</a>
        <button class="btn btn-secondary btn-sm" id="extCopyToken">复制采集令牌</button>
        <span class="micro" style="margin-left:auto">版本 1.0.0 · Chrome / Edge</span>
      </div>
      <div class="block-title">安装三步</div>
      <ol class="note" style="margin:0;padding-left:20px;line-height:2">
        <li>解压下载的 zip</li>
        <li>打开 <code>chrome://extensions</code> → 右上角打开「开发者模式」→ 点「加载已解压的扩展程序」→ 选中解压出的 <code>jobpilot-extension</code> 目录</li>
        <li>点插件图标 → 在「设置」里填同步地址(如 <code>http://192.168.66.130:8000</code>)和下面的令牌 → 保存并测试连接</li>
      </ol>
      <div class="notice-box" style="margin-top:var(--s3)">
        <strong>同步地址可改</strong>:插件默认指向本机,你也可以填服务器地址;
        提交时只发送当前页可见文字与站点名称,不附带任何 Cookie。
      </div>
    </div>
    <div class="card panel" style="margin-top:16px">
      <div class="panel-head"><h3>公司招聘板同步</h3>
        <span class="micro">Greenhouse / Lever / Ashby 公开接口</span></div>
      <p class="note" style="margin-bottom:10px">这些是公司自己的招聘系统(ATS)公开接口:无登录、无 Cookie。
        填公司 token(招聘板网址里的那段,如 <code>boards.greenhouse.io/<b>gitlab</b></code>),一次最多 10 家。</p>
      <div class="filterbar" style="margin-bottom:8px">
        <select id="atsProvider" style="width:150px">
          <option value="greenhouse">Greenhouse</option>
          <option value="lever">Lever</option>
          <option value="ashby">Ashby</option>
        </select>
        <input type="text" id="atsTokens" placeholder="gitlab, stripe(逗号分隔)" style="flex:1;min-width:220px"/>
        <input type="number" id="atsLimit" value="30" min="1" max="100" style="width:92px"/>
        <button class="btn btn-primary btn-sm" id="atsSyncBtn" onclick="syncAts(this)">同步</button>
      </div>
      <div id="atsResult"></div>
    </div>
    <div class="card panel" id="captureCard" style="margin-top:var(--s4)">
      <div class="panel-head">
        <h3>采集岗位内容</h3>
        <span class="tag blue">用户本人触发 · 不接触 Cookie</span>
      </div>
      <div id="captureCardBody"><div class="empty-state">加载中…</div></div>
    </div>
    <div class="card panel" style="margin-top:16px">
      <div class="panel-head"><h3>我的连接(${conns.length})</h3></div>
      ${conns.length ? conns.map((c) => `
        <div class="settings-row">
          <div><strong>${esc(c.source_name)}</strong><p>${c.mode === "manual" ? "手动导入" : c.mode === "official_api" ? "官方 API" : "本地浏览器"} · 最近同步 ${fmtTime(c.last_sync_at)}</p></div>
          <div style="display:flex;align-items:center;gap:8px">
            <span class="tag ${c.status === "active" ? "green" : c.status === "pending" ? "yellow" : "gray"}">${c.status === "active" ? "active" : c.status === "pending" ? "等待授权核验" : esc(c.status)}</span>
            ${c.status !== "revoked" ? `<button class="btn btn-danger btn-sm" onclick="revokeConn('${c.id}')">撤销</button>` : ""}
          </div>
        </div>`).join("") : '<div class="empty-state" style="padding:20px 12px">暂无连接。手动导入无需连接即可使用;撤销连接会停止相关监测任务并记录审计。</div>'}
    </div>`;
  document.getElementById("mohrssSync").onclick = async () => {
    const btn = document.getElementById("mohrssSync");
    const box = document.getElementById("mohrssResult");
    btn.disabled = true;
    btn.textContent = "同步中…";
    box.innerHTML = '<p class="note">正在从 job.mohrss.gov.cn 拉取公开数据(每页间休眠 1.5 秒)…</p>';
    try {
      const r = await api("POST", "/sources/mohrss/sync", {
        pages: Number(document.getElementById("mohrssPages").value),
        keyword: document.getElementById("mohrssKeyword").value.trim(),
        area: document.getElementById("mohrssArea").value.trim(),
      });
      box.innerHTML = r.ok
        ? `<div class="callout ok" style="margin-top:10px">
             <strong class="text-ok">同步完成</strong>
             <div class="note">新导入 ${r.imported} 条 · 更新 ${r.updated} 条 · 跳过(重复/缺字段) ${r.skipped} 条<br/>授权依据: ${esc(r.authorization_basis)}</div>
             <button class="btn btn-primary btn-sm" style="margin-top:8px" onclick="renderPage('jobs')">去岗位发现查看 →</button>
           </div>`
        : `<div class="note text-danger" style="margin-top:10px">同步失败: ${esc(r.error || "未知错误")}(已导入 ${r.imported} 条)</div>`;
      if (r.ok) refreshNotifications();
    } catch (e) {
      box.innerHTML = `<div class="note text-danger" style="margin-top:10px">同步失败: ${esc(e.message)}</div>`;
    } finally {
      btn.disabled = false;
      btn.textContent = "同步真实岗位";
    }
  };
  bindBrowserPanel();
  loadCaptureCard();
}

/** 采集卡片:采集器(无需安装)+ 书签三种装法 + 站点与采集记录 */
async function loadCaptureCard() {
  const box = document.getElementById("captureCardBody");
  if (!box) return;
  try {
    const [info, history] = await Promise.all([
      api("GET", "/capture/info"),
      api("GET", "/capture/history?limit=8").catch(() => []),
    ]);
    box.innerHTML = `
      ${!window.isSecureContext ? `<div class="callout warn" style="margin-bottom:var(--s4)">
          <strong>当前通过 HTTP + IP 地址访问,浏览器已禁用剪贴板写入</strong>
          <div class="micro" style="margin-top:4px">这不是采集功能的问题:Chrome 只允许 HTTPS 或 127.0.0.1/localhost 写入剪贴板。三条免复制的路子:</div>
          <div class="micro">① <b>用「采集器」标签</b>(推荐):Ctrl+A 复制页面 → 粘贴 → 解析 → 入库,全程不需要剪贴板 API;</div>
          <div class="micro">② <b>拖拽书签</b>:直接把按钮拖到书签栏,不经过复制;</div>
          <div class="micro">③ 想用上「复制」按钮:做本机端口转发后访问 <code>http://127.0.0.1:8000</code>(例:<code>ssh -L 8000:127.0.0.1:8000 miku@192.168.66.130</code>),或给服务配 HTTPS。</div>
        </div>` : ""}
            <div class="notice-box"><strong>不用装任何东西。</strong>在岗位页按 <b>Ctrl+A</b> 全选、<b>Ctrl+C</b> 复制,粘贴到下面;识别结果可逐字段修改后再入库。</div>
      <div class="field"><label for="capText">页面正文 *</label>
        <textarea id="capText" placeholder="把岗位页面内容粘贴到这里(整页复制也没关系,系统只取岗位相关部分)" style="min-height:130px"></textarea></div>
      <div class="field"><label for="capUrl">页面地址(可选,用于识别来源站点)</label>
        <input type="text" id="capUrl" placeholder="https://www.zhipin.com/job_detail/....html"/></div>
      <div class="row-actions">
        <button class="btn btn-primary btn-sm" id="capPreview">解析预览</button>
        <button class="btn btn-secondary btn-sm" id="capClear">清空</button>
        <span class="micro" style="margin-left:auto">服务地址:${esc(info.app_origin)}</span>
      </div>
      <div id="capPreviewBox" style="margin-top:var(--s4)"></div>


      <div class="block-title">支持站点与授权状态</div>
      <div class="point-list">
        ${info.platforms.map((p) => `
          <div class="point"><span class="mark">·</span>
            <span><b>${esc(p.name)}</b> ${esc(p.hosts)}
              <span class="tag ${p.authorization === "官方公开信息,可同步" ? "green" : "yellow"}" style="margin-left:6px">${esc(p.authorization)}</span></span>
          </div>`).join("")}
      </div>

      <div class="block-title">边界与承诺</div>
      <div class="point-list">
        <div class="point"><span class="mark">✓</span><span><b>凭证</b> ${esc(info.policy.cookie)}</span></div>
        <div class="point"><span class="mark">✓</span><span><b>范围</b> ${esc(info.policy.scope)}</span></div>
        <div class="point"><span class="mark">✓</span><span><b>触发</b> ${esc(info.policy.trigger)}</span></div>
        <div class="point"><span class="mark">✓</span><span><b>用途</b> ${esc(info.policy.usage)}</span></div>
      </div>

      <div class="block-title">最近采集(${history.length})</div>
      ${history.length ? `<div class="point-list">${history.map((h) => `
        <div class="point"><span class="mark">↧</span>
          <span><b>${esc(h.title)}</b> · ${esc(h.company_name || "—")} · ${esc(h.source_name)}
            <div class="micro" style="margin-top:2px">${esc(h.capture_host || "本机粘贴")} · ${fmtTime(h.last_seen_at)} ·
              ${h.source_url ? `<a class="text-link" href="${esc(h.source_url)}" target="_blank" rel="noopener noreferrer">原页面</a>` : ""}
              <button class="text-link" onclick="openJobDetail('${h.id}')">查看岗位</button></div>
          </span></div>`).join("")}</div>`
        : '<div class="empty-state" style="padding:18px 12px">还没有采集记录。用上方「采集器」粘贴一次即可。</div>'}`;

    // 标签页切换
    box.querySelectorAll("[data-ctab]").forEach((btn) => {
      btn.onclick = () => {
        box.querySelectorAll("[data-ctab]").forEach((b) => b.classList.toggle("active", b === btn));
        ["Collector", "Drag", "Manual"].forEach((k) => {
          const el = document.getElementById("pane" + k);
          if (el) el.hidden = el.id !== "pane" + btn.dataset.ctab.charAt(0).toUpperCase() + btn.dataset.ctab.slice(1);
        });
      };
    });

    // 插件安装卡片:复制采集令牌(插件设置里要粘贴这个)
    const extCopy = document.getElementById("extCopyToken");
    if (extCopy) extCopy.onclick = async () => {
      const r = await copyTextSmart(info.token, "粘贴到插件「设置 → 采集令牌」里。");
      if (r.ok) toast("采集令牌已复制");
    };

    // 三层降级:Clipboard API(HTTP+非本机地址下不存在) → execCommand → 弹出可选全文
    const doCopy = async () => {
      const r = await copyTextSmart(info.bookmarklet,
        "粘贴到书签的「网址/URL」栏后,Chrome 会抹掉开头的 javascript:,请手动补回。");
      if (r.ok) toast(r.method === "clipboard" ? "已复制" : "已复制(兼容方式)");
      // 全部失败时 copyTextSmart 已展示可选中全文
    };
    ["copyBookmark", "copyBookmark2"].forEach((id) => {
      const el = document.getElementById(id);
      if (el) el.onclick = doCopy;
    });

    document.getElementById("capClear").onclick = () => {
      document.getElementById("capText").value = "";
      document.getElementById("capUrl").value = "";
      document.getElementById("capPreviewBox").innerHTML = "";
    };

    // 自动搜索采集:后端会串起"旁听→搜索页→滚动→入库",耗时随滚动轮数增长
    const acRun = document.getElementById("acRun");
    if (acRun) acRun.onclick = async () => {
      const st = document.getElementById("acState");
      const out = document.getElementById("acResult");
      const body = {
        platform: document.getElementById("acPlatform").value,
        keyword: document.getElementById("acKeyword").value.trim(),
        city: document.getElementById("acCity").value.trim(),
        pages: Number(document.getElementById("acPages").value) || 3,
      };
      if (body.keyword.length < 2) { toast("请填写搜索关键词"); return; }
      acRun.disabled = true;
      out.innerHTML = "";
      st.textContent = "采集中(打开搜索页 → 逐轮滚动)…";
      try {
        const r = await api("POST", "/collect/auto", body);
        st.textContent = `完成 · 命中 ${r.matched_responses || 0} 个响应 · 识别 ${r.collected} 条`;
        out.innerHTML = `${r.need_login ? `<div class="callout warn" style="margin-bottom:var(--s3)">
            <strong>当前未登录</strong>
            <div class="micro" style="margin-top:4px">已入库的岗位<strong>没有薪资</strong>。
            请在实时画面里登录 BOSS 后重新采集。</div></div>` : ""}
          <div class="callout ok"><strong class="text-ok">新入库 ${r.imported} 条${r.skipped ? `,重复跳过 ${r.skipped} 条` : ""}</strong>
            <div class="micro" style="margin-top:4px">依据:${esc(r.authorization_basis || "")}</div>
            ${(r.errors || []).length ? `<div class="micro text-danger">${r.errors.map(esc).join(" · ")}</div>` : ""}
            <div class="row-actions" style="margin-top:8px">
              <button class="btn btn-primary btn-sm" onclick="renderPage('jobs')">去岗位发现</button>
            </div></div>`;
        if (r.imported) toast(`已采集入库 ${r.imported} 条`);
      } catch (e) {
        st.textContent = "失败";
        out.innerHTML = `<div class="callout danger"><strong class="text-danger">采集失败</strong>
          <div class="micro" style="margin-top:4px">${esc(e.message)}</div></div>`;
      } finally {
        acRun.disabled = false;
      }
    };
    document.getElementById("capPreview").onclick = () => capturePreview(info.token);
  } catch (e) {
    box.innerHTML = `<div class="empty-state">采集信息加载失败:${esc(e.message)}</div>`;
  }
}

/** 一键同步公开岗位(官方公开数据,零配置) */
window.syncPublicJobs = async function (btn) {
  const old = btn ? btn.textContent : "";
  if (btn) { btn.disabled = true; btn.textContent = "同步中…"; }
  toast("正在拉取中国公共招聘网的公开岗位…");
  try {
    const r = await api("POST", "/sources/mohrss/sync", { pages: 2, keyword: "", area: "" });
    if (r.ok) {
      toast(`已同步:新增 ${r.imported} 条,更新 ${r.updated} 条`);
      renderPage("jobs");
    } else {
      toast("同步失败:" + (r.error || "未知错误"));
      if (btn) { btn.disabled = false; btn.textContent = old; }
    }
  } catch (e) {
    toast("同步失败:" + e.message);
    if (btn) { btn.disabled = false; btn.textContent = old; }
  }
};

window.clearJobFilters = function () {
  ["fKeyword", "fCity"].forEach((id) => { const el = document.getElementById(id); if (el) el.value = ""; });
  ["fTrack", "fSource", "fSort"].forEach((id) => { const el = document.getElementById(id); if (el) el.value = ""; });
  renderPage("jobs");
};

/** 采集编辑器(可复用):解析预览 -> 字段可改 -> 确认入库。pre 为元素 id 前缀。 */
async function mountCaptureEditor(opts) {
  const { box, text, url, token, channel = "paste", pre = "cf", onDone } = opts;
  if (!box) return;
  box.innerHTML = '<div class="empty-state" style="padding:16px">识别中…</div>';
  try {
    const p = await api("POST", "/capture/preview", { token, text, page_url: url || "" });
    const noteList = p.confidence_notes || [];
    const id = (k) => pre + k;
    box.innerHTML = `
      <div class="panel-head"><h3>识别结果(可修改)</h3>
        <span class="micro">${p.text_length} 字符 · ${esc(p.source_name)}</span></div>
      ${noteList.length ? `<div class="callout warn" style="margin-bottom:var(--s3)">
          <strong>${noteList.length} 项需要确认</strong>
          <div class="micro" style="margin-top:4px">${noteList.map(esc).join(" · ")}</div></div>` : ""}
      <div class="field-grid">
        <div class="field"><label for="${id("Title")}">岗位名称 *</label>
          <input type="text" id="${id("Title")}" value="${esc(p.title)}"/></div>
        <div class="field"><label for="${id("Company")}">公司</label>
          <input type="text" id="${id("Company")}" value="${esc(p.company_name || "")}"/></div>
        <div class="field"><label for="${id("City")}">城市</label>
          <input type="text" id="${id("City")}" value="${esc(p.city || "")}"/></div>
        <div class="field"><label for="${id("Salary")}">薪资(如 25-35K 或 400-500元/天)</label>
          <input type="text" id="${id("Salary")}" value="${esc(p.salary_display || "")}"/></div>
        <div class="field" style="grid-column:span 2"><label for="${id("Track")}">职业类型</label>
          <select id="${id("Track")}">
            <option value="white_collar" ${p.career_track !== "blue_collar" ? "selected" : ""}>白领 / 专业型</option>
            <option value="blue_collar" ${p.career_track === "blue_collar" ? "selected" : ""}>蓝领 / 技能型</option>
          </select></div>
        <div class="field" style="grid-column:span 4"><label for="${id("Desc")}">岗位正文(可删掉无关内容)</label>
          <textarea id="${id("Desc")}" style="min-height:110px">${esc(p.description_text)}</textarea></div>
      </div>
      <label class="checkline" style="display:flex;margin:var(--s3) 0">
        <input type="checkbox" id="${id("Attest")}" checked/> 我确认以上内容是我本人主动获取并有权处理,仅用于个人求职辅助
      </label>
      <div class="row-actions">
        <button class="btn btn-primary btn-sm" id="${id("Save")}">确认入库</button>
        <button class="btn btn-secondary btn-sm" id="${id("Cancel")}">放弃</button>
        <span class="micro" style="margin-left:auto">来源:${esc(p.capture_host || "本机粘贴")} · 平台许可待确认</span>
      </div>`;
    document.getElementById(id("Cancel")).onclick = () => { box.innerHTML = ""; };
    document.getElementById(id("Save")).onclick = async () => {
      const btn = document.getElementById(id("Save"));
      btn.disabled = true; btn.textContent = "入库中…";
      try {
        const r = await api("POST", "/capture", {
          token,
          page_url: url || undefined,
          page_title: "",
          text,
          attested: document.getElementById(id("Attest")).checked,
          channel,
          overrides: {
            title: document.getElementById(id("Title")).value,
            company_name: document.getElementById(id("Company")).value,
            city: document.getElementById(id("City")).value,
            career_track: document.getElementById(id("Track")).value,
            salary_text: document.getElementById(id("Salary")).value,
            description_text: document.getElementById(id("Desc")).value,
          },
        });
        box.innerHTML = `<div class="callout ok"><strong class="text-ok">已入库${r.status === "updated" ? "(已存在,更新)" : ""}</strong>
          <div class="micro" style="margin-top:4px">${esc(r.title)} · ${esc(r.company_name || "—")} · ${esc(r.city || "—")} · ${esc(r.salary_display || "面议")} · ${esc(r.source_name)}</div>
          <div class="micro">${esc(r.note)}</div></div>`;
        toast("已入库" + (r.matched_queued ? ",正在匹配" : ""));
        if (onDone) onDone(r);
      } catch (e) {
        toast(e.message);
        btn.disabled = false; btn.textContent = "确认入库";
      }
    };
  } catch (e) {
    box.innerHTML = `<div class="callout danger"><strong class="text-danger">识别失败</strong>
      <div class="micro" style="margin-top:4px">${esc(e.message)}</div></div>`;
  }
}

/** 采集器标签页入口 */
async function capturePreview(token) {
  const box = document.getElementById("capPreviewBox");
  const text = document.getElementById("capText").value;
  const url = document.getElementById("capUrl").value.trim();
  if (text.trim().length < 20) { toast("内容太短,请复制岗位页面正文"); return; }
  await mountCaptureEditor({
    box, text, url, token, channel: "paste", pre: "cf",
    onDone: () => setTimeout(() => loadCaptureCard(), 1200),
  });
}

/** 判断粘贴内容是否像岗位页面(避免把普通文本当成采集) */
function looksLikeJobPage(t) {
  if (!t || t.length < 120) return false;
  const keys = ["职责", "任职要求", "薪资", "经验", "学历", "公司", "岗位", "招聘", "全职", "兼职", "工期", "结算"];
  return keys.filter((k) => t.includes(k)).length >= 3;
}

/** 全局粘贴采集:在任意招聘页 Ctrl+A/Ctrl+C,回到应用按 Ctrl+V 即出采集窗 */
window.openPasteModal = async function (presetText) {
  const info = await api("GET", "/capture/info").catch(() => null);
  if (!info) { toast("采集服务不可用"); return; }
  const text = presetText || "";
  openModal(`
    <div class="modal-head"><h3>粘贴岗位内容</h3><button class="modal-close" onclick="closeModal()">×</button></div>
    <div class="notice-box">在招聘网站的<b>岗位详情页</b>按 <b>Ctrl+A</b> 全选、<b>Ctrl+C</b> 复制,在这里按 <b>Ctrl+V</b>。
      识别结果可以逐字段修改后再入库。</div>
    <div class="field"><label for="pmUrl">页面地址(可选,用于识别来源站点)</label>
      <input type="text" id="pmUrl" placeholder="https://www.zhipin.com/job_detail/....html"/></div>
    <div id="pmBox">${text ? "" : '<div class="empty-state" style="padding:22px 12px">等待粘贴…(按 Ctrl+V)</div>'}</div>
    <div class="modal-actions">
      <button class="btn btn-secondary" onclick="closeModal()">关闭</button>
      <button class="btn btn-primary" id="pmParse" ${text ? "" : "disabled"}>识别并入库</button>
    </div>`);
  const run = (t) => {
    if (!t || t.trim().length < 20) { toast("内容太短,请在岗位详情页全选复制"); return; }
    mountCaptureEditor({
      box: document.getElementById("pmBox"),
      text: t,
      url: (document.getElementById("pmUrl") || {}).value || "",
      token: info.token, channel: "paste", pre: "pm",
      onDone: () => { toast("已加入岗位库"); setTimeout(() => { closeModal(); renderPage("jobs"); }, 900); },
    });
  };
  if (text) run(text);
  document.getElementById("pmParse").onclick = () => {
    const el = document.getElementById("pmBox");
    const t = el && el.dataset.pasted ? el.dataset.pasted : lastPasteText;
    run(t || "");
  };
  // 弹窗内直接粘贴也接住
  document.getElementById("modalBox").addEventListener("paste", (e) => {
    const t = (e.clipboardData || window.clipboardData).getData("text");
    if (t && t.length > 20) {
      e.preventDefault();
      lastPasteText = t;
      const box = document.getElementById("pmBox");
      if (box) box.dataset.pasted = t;
      const btn = document.getElementById("pmParse");
      if (btn) btn.disabled = false;
      run(t);
    }
  });
};

let lastPasteText = "";
document.addEventListener("paste", (e) => {
  const el = document.activeElement;
  const inField = el && (el.tagName === "TEXTAREA" || el.tagName === "INPUT" || el.isContentEditable);
  if (inField) return;                       // 用户正在输入框里粘贴,不抢事件
  const t = (e.clipboardData || window.clipboardData) || {};
  const text = t.getData ? t.getData("text") : "";
  if (!looksLikeJobPage(text)) return;       // 不像岗位页就不打扰
  lastPasteText = text;
  e.preventDefault();
  window.openPasteModal(text);
});

// ---- 本地浏览器模块交互(面板内联;无原生弹窗) ----
async function renderActLog() {
  const box = document.getElementById("actLogBox");
  if (!box) return;
  try {
    const d = await api("GET", "/browser/actions");
    box.innerHTML = d.actions.length
      ? d.actions.map((a) => `<div style="padding:5px 0;border-bottom:1px solid var(--line)">
          <span class="${a.ok ? "system-ok" : "system-bad"}">${a.ok ? "✓" : "✕"}</span>
          <strong>${esc(a.kind)}</strong>
          <span class="muted">${esc(a.ts)}</span>
          ${a.detail.selector ? `<span class="muted">· ${esc(a.detail.selector)}</span>` : ""}
          ${a.detail.url ? `<span class="muted">· ${esc(a.detail.url.slice(0, 50))}</span>` : ""}
          ${a.error ? `<span class="text-danger">${esc(a.error)}</span>` : ""}
        </div>`).join("")
      : "暂无动作记录。点击/输入/读取会记录在这里(含云端部署时的远程操作轨迹)。";
  } catch { box.textContent = "日志加载失败"; }
}
function bindBrowserPanel() {
  // 统一处理浏览器动作异常:425=需人工验证(暂停),429=频控退避
  const onErr = (e) => {
    if (e.status === 425) {
      showVerificationNotice(document.getElementById("browserPanelResult"), e.payload || {});
      toast("已暂停自动操作:请在实时画面中手动完成验证");
    } else if (e.status === 429) {
      const wait = (e.payload && e.payload.retry_after_seconds) || 0;
      toast(`导航过于频繁,请 ${wait} 秒后再试`);
    } else {
      toast(e.message);
    }
  };
  const startBtn = document.getElementById("browserStartBtn");
  if (startBtn) startBtn.onclick = async () => {
    startBtn.disabled = true;
    startBtn.textContent = "启动中…";
    try {
      const r = await api("POST", "/browser/start", {});
      toast(`隔离浏览器已启动(${r.browser || "chromium"})· 无头运行,可在下方远程操作页面`);
      renderPage("sources");
    } catch (e) { toast(e.message); startBtn.disabled = false; startBtn.textContent = "启动隔离浏览器"; }
  };
  const nav = document.getElementById("actNav");
  if (nav) nav.onclick = async () => {
    const url = document.getElementById("actUrl").value.trim();
    if (!url) { toast("请输入 URL"); return; }
    try { await api("POST", "/browser/navigate", { url }); toast("已打开"); renderActLog(); }
    catch (e) { onErr(e); }
  };
  const clickBtn = document.getElementById("actClick");
  if (clickBtn) clickBtn.onclick = async () => {
    const selector = document.getElementById("actSelector").value.trim();
    if (!selector) { toast("请输入 selector"); return; }
    try {
      const r = await api("POST", "/browser/act/click", { selector });
      toast(r.ok ? `已点击: ${esc(r.clicked || "")}` : `未命中: ${esc(r.error || "")}`);
      renderActLog();
    } catch (e) { onErr(e); }
  };
  const typeBtn = document.getElementById("actType");
  if (typeBtn) typeBtn.onclick = async () => {
    const selector = document.getElementById("actSelector").value.trim();
    const text = document.getElementById("actText").value;
    if (!selector) { toast("请输入 selector"); return; }
    try {
      const r = await api("POST", "/browser/act/type", { selector, text });
      toast(r.ok ? "已输入并触发 input/change" : `未命中: ${esc(r.error || "")}`);
      renderActLog();
    } catch (e) { onErr(e); }
  };
  const readBtn = document.getElementById("actRead");
  if (readBtn) readBtn.onclick = async () => {
    const selector = document.getElementById("actSelector").value.trim() || "body";
    try {
      const r = await api("POST", "/browser/act/read", { selector });
      openModal(`
        <div class="modal-head"><h3>元素文本(${esc(selector)})</h3><button class="modal-close" onclick="closeModal()">×</button></div>
        <div class="code-box tall">${esc((r.text || "(空)").slice(0, 3000))}</div>
        <div class="modal-actions"><button class="btn btn-secondary" onclick="closeModal()">关闭</button></div>`);
      renderActLog();
    } catch (e) { onErr(e); }
  };
  const rf = document.getElementById("actRefresh");
  if (rf) rf.onclick = renderActLog;
  const so = document.getElementById("screenOpenBtn");
  if (so) so.onclick = openScreenMirror;
  renderActLog();
}

// ---- 实时画面镜像:截图轮询 + 坐标点击 + 键盘输入(应用内直视并操作远端页面,可验证登录) ----
let _mirror = null; // {timer, img, vp, modal}

function openScreenMirror() {
  openModal(`
    <div class="modal-head"><h3>隔离浏览器 · 实时画面</h3><button class="modal-close" onclick="closeScreenMirror()">×</button></div>
    <div id="mirrorInfo" class="note" style="margin-bottom:8px">连接中…</div>
    <div id="mirrorWrap" class="mirror-wrap">
      <img id="mirrorImg" style="display:block;width:100%;cursor:crosshair" alt="实时画面"/>
      <div id="mirrorHint" class="mirror-hint">等待画面…</div>
    </div>
    <div class="mirror-bar">
      <input type="text" id="mirrorText" placeholder="输入文本(先点击页面输入框聚焦,再键入)"/>
      <button class="btn btn-primary btn-sm" id="mirrorType">键入</button>
      <button class="btn btn-secondary btn-sm" data-mkey="Enter" title="回车:提交表单/登录">↵ 回车</button>
      <button class="btn btn-secondary btn-sm" data-mkey="Tab" title="Tab:跳到下一个输入框">Tab</button>
      <button class="btn btn-quiet btn-sm" data-mkey="Backspace" title="退格">⌫</button>
      <label class="micro" for="mirrorQuality" style="margin-left:auto">画质</label>      <select id="mirrorQuality" class="select-sm" style="min-width:92px">
        <option value="45" selected>流畅</option>
        <option value="65">标准</option>
        <option value="85">清晰</option>
      </select>
      <button class="btn btn-secondary btn-sm" id="mirrorUp" title="向上滚动" aria-label="向上滚动">↑</button>
      <button class="btn btn-secondary btn-sm" id="mirrorDown" title="向下滚动" aria-label="向下滚动">↓</button>
      <button class="btn btn-quiet btn-sm" id="mirrorStop">暂停画面</button>
    </div>
    <div class="mirror-bar" style="margin-top:8px">
      <span class="micro" style="align-self:center">采集会话</span>
      <select id="collectPlatform" class="select-sm" style="min-width:110px">
        <option value="boss">BOSS直聘</option>
        <option value="zhaopin">智联招聘</option>
        <option value="yupao">鱼泡直聘</option>
      </select>
      <button class="btn btn-primary btn-sm" id="collectStart">开始旁听</button>
      <button class="btn btn-secondary btn-sm" id="collectStop" disabled>结束并入库</button>
      <span class="micro" id="collectState" style="align-self:center;margin-left:auto">未开始</span>
    </div>
    <div class="callout" style="margin:8px 0 0">
      <strong>采集会话怎么用</strong>
      <div class="micro" style="margin-top:4px">点「开始旁听」后,你在画面里正常搜索、筛选、翻页;应用只<strong>被动旁听页面自己发出的岗位列表接口</strong>,不构造请求、不读 Cookie、不保存原始响应。</div>
      <div class="micro" style="margin-top:2px">注意:BOSS <strong>未登录时接口不返回薪资</strong>(实测 salaryDesc 为空)。要拿到薪资请先在画面里登录,再开始旁听。</div>
    </div>
    <div class="micro" style="margin:8px 0 0">画面上可<b>直接按住拖动</b>(滑块验证、拖拽排序):你的鼠标动作被原样转发,拖动中帧率自动提高。系统不识别缺口、不生成拟人轨迹、不自动重试验证 —— 滑动验证由你本人完成。</div>
    <div class="mirror-bar">
    </div>
    <p class="note" style="margin-top:8px">点击画面 = 真实点击远端页面(适合扫码/验证码/登录确认);每次操作记录在动作日志。截图约每 0.8 秒刷新。</p>
  `);
  const img = document.getElementById("mirrorImg");
  const hint = document.getElementById("mirrorHint");
  const info = document.getElementById("mirrorInfo");
  _mirror = { timer: null, vp: null, paused: false };

  const refresh = async () => {
    if (!_mirror || _mirror.paused) return;
    const q = document.getElementById("mirrorQuality")?.value || "65";
    try {
      const r = await api("GET", `/browser/screen?quality=${q}`);
      if (!_mirror) return;
      _mirror.vp = r.viewport || {};
      img.src = r.image;
      hint.style.display = "none";
      info.innerHTML = `<strong>${esc(r.page_title || "(无标题)")}</strong> · ${esc((r.page_url || "").slice(0, 70))}`;
      if (r.need_verification) {
        _mirror.needVerify = true;
        info.innerHTML += `<div class="callout warn" style="margin-top:8px">
            <strong>站点要求人工验证</strong>
            <div class="micro" style="margin-top:4px">${esc(r.verification_hint || "")}</div>
            <div class="micro">你现在可以直接在画面上点击、输入完成验证;系统不会代填或破解验证码。</div>
            <button class="btn btn-primary btn-sm" style="margin-top:8px" onclick="guardResolved()">我已完成验证</button>
          </div>`;
      } else if (_mirror.needVerify) {
        _mirror.needVerify = false;
      }
    } catch (e) {
      info.innerHTML = `<span class="text-danger">画面中断:</span> ${esc(e.message)} · 正在自动重连…`;
    }
  };
  refresh();
  // 帧率自适应:空闲 900ms;指针按下期间 220ms(拖滑块必须有即时反馈,否则拖不动)
  const loop = () => {
    if (!_mirror) return;
    // 后端每帧已压到 1 次 CDP 往返(实测中位 34ms),因此可用更高帧率
    // 空闲帧率 500ms:实测封锁事件后对站点友好优先;拖动时仍 110ms 保证跟手
    const wait = _mirror.paused ? 1200 : (_mirror.dragging ? 110 : 500);
    _mirror.timer = setTimeout(() => { Promise.resolve(refresh()).finally(loop); }, wait);
  };
  _mirror.timer = setTimeout(() => { Promise.resolve(refresh()).finally(loop); }, 400);

  // 指针中继:把你在画面里的按下/移动/松开原样送到远端页面(滑动验证由你本人完成)
  const toPage = (ev) => {
    const rect = img.getBoundingClientRect();
    const sx = (_mirror.vp.w || rect.width) / rect.width;
    const sy = (_mirror.vp.h || rect.height) / rect.height;
    return { x: Math.round((ev.clientX - rect.left) * sx), y: Math.round((ev.clientY - rect.top) * sy) };
  };
  let downAt = null, moved = false, pending = null, sending = false;
  img.style.touchAction = "none";
  img.style.cursor = "crosshair";

  const sendMove = (p) => {
    pending = p;                      // 只发最新位置:避免慢网络下事件堆积
    if (sending) return;
    sending = true;
    (async () => {
      while (pending) {
        const q = pending; pending = null;
        try { await api("POST", "/browser/screen/pointer", { phase: "move", x: q.x, y: q.y }); }
        catch { break; }
        await new Promise((r) => setTimeout(r, 40));   // 约 25fps,避免打爆后端
      }
      sending = false;
    })();
  };

  // 指针事件必须严格串行:down/move/up 各自 await 时,慢网络下 up 可能先于 down 送达,
  // 页面就收不到一次完整点击。这里用一条 Promise 链保证发送顺序。
  let chain = Promise.resolve();
  const sendPointer = (payload) => {
    chain = chain.then(async () => {
      try { await api("POST", "/browser/screen/pointer", payload); }
      catch (e) { onErr(e); }
    });
    return chain;
  };

  img.addEventListener("pointerdown", (ev) => {
    if (!_mirror || !_mirror.vp) return;
    ev.preventDefault();
    try { img.setPointerCapture(ev.pointerId); } catch {}
    const p = toPage(ev);
    downAt = p; moved = false; pending = null; _mirror.dragging = true;
    sendPointer({ phase: "down", x: p.x, y: p.y });
  });

  img.addEventListener("pointermove", (ev) => {
    if (!downAt || !_mirror) return;
    const p = toPage(ev);
    if (Math.abs(p.x - downAt.x) > 2 || Math.abs(p.y - downAt.y) > 2) moved = true;
    if (moved) sendMove(p);
  });

  const endPointer = (ev) => {
    if (!downAt || !_mirror) return;
    const p = toPage(ev);
    const wasMoved = moved;
    downAt = null; moved = false;
    sendPointer({ phase: "up", x: p.x, y: p.y }).then(() => {
      _mirror && (_mirror.dragging = false);
      setTimeout(() => _mirror && refresh(), 120);
      toast(wasMoved ? `已拖动到 (${p.x}, ${p.y})` : `已点击 (${p.x}, ${p.y})`);
    });
  };
  img.addEventListener("pointerup", endPointer);
  img.addEventListener("pointercancel", endPointer);

  const typeBtn = document.getElementById("mirrorType");
  typeBtn.onclick = async () => {
    const t = document.getElementById("mirrorText").value;
    if (!t) { toast("先输入文本"); return; }
    document.getElementById("mirrorText").value = "";
    try { await api("POST", "/browser/screen/type", { text: t }); toast("已键入(需先点击页面输入框聚焦)"); setTimeout(refresh, 400); }
    catch (e) { onErr(e); }
  };
  document.getElementById("mirrorText").addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); typeBtn.click(); }
  });
  const cs = document.getElementById("collectState");
  const btnStart = document.getElementById("collectStart");
  const btnStop = document.getElementById("collectStop");
  const renderState = (st) => {
    if (!st || !st.active) {
      cs.textContent = st && st.collected != null ? `上次采集 ${st.collected} 条` : "未开始";
      btnStart.disabled = false; btnStop.disabled = true;
      return;
    }
    cs.textContent = `旁听中 · 命中 ${st.matched_responses || 0} 个响应 · 已识别 ${st.collected || 0} 条`;
    btnStart.disabled = true; btnStop.disabled = false;
  };
  const pollCollect = async () => {
    if (!_mirror) return;
    try { renderState(await api("GET", "/collect/state")); } catch {}
  };
  pollCollect();
  const collectTimer = setInterval(pollCollect, 2500);
  _mirror.collectTimer = collectTimer;

  btnStart.onclick = async () => {
    btnStart.disabled = true;
    try {
      const platform = document.getElementById("collectPlatform").value;
      const r = await api("POST", "/collect/start", { platform });
      toast(`已开始旁听 ${r.label}:现在搜索、翻页都会被动采集`);
      pollCollect();
    } catch (e) { toast(e.message); btnStart.disabled = false; }
  };
  btnStop.onclick = async () => {
    btnStop.disabled = true;
    try {
      const r = await api("POST", "/collect/stop", {});
      toast(`采集结束:识别 ${r.collected} 条,新入库 ${r.imported} 条${r.skipped ? `(重复跳过 ${r.skipped})` : ""}`);
      if (r.errors && r.errors.length) setTimeout(() => toast(r.errors[0]), 900);
      clearInterval(collectTimer);
      renderState({ active: false, collected: r.collected });
      if (r.imported) setTimeout(() => renderPage("jobs"), 800);
    } catch (e) { toast(e.message); btnStop.disabled = false; }
  };

  document.querySelectorAll("[data-mkey]").forEach((b) => {
    b.onclick = async () => {
      try {
        await api("POST", "/browser/screen/key", { key: b.dataset.mkey });
        toast("已发送 " + b.dataset.mkey);
        setTimeout(refresh, 120);
      } catch (e) { onErr(e); }
    };
  });
  document.getElementById("mirrorStop").onclick = () => {
    if (!_mirror) return;
    _mirror.paused = !_mirror.paused;
    document.getElementById("mirrorStop").textContent = _mirror.paused ? "恢复画面" : "暂停画面";
    if (!_mirror.paused) refresh();
  };

  const scrollBy = async (dy) => {
    try {
      await api("POST", "/browser/screen/scroll", { dy });
      setTimeout(refresh, 250);
    } catch (e) { onErr(e); }
  };
  const up = document.getElementById("mirrorUp");
  const down = document.getElementById("mirrorDown");
  if (up) up.onclick = () => scrollBy(-420);
  if (down) down.onclick = () => scrollBy(420);
  document.getElementById("mirrorQuality").addEventListener("change", refresh);
}

function closeScreenMirror() {
  if (_mirror) {
    clearTimeout(_mirror.timer);
    if (_mirror.collectTimer) clearInterval(_mirror.collectTimer);
    _mirror = null;
  }
  closeModal();
}
window.browserStart = async function () {
  toast("正在启动隔离浏览器…");
  try {
    const r = await api("POST", "/browser/start", {});
    toast(`浏览器已启动(${r.browser || "chromium"})`);
    renderPage("sources");
  } catch (e) { toast(e.message); }
};
window.browserStop = async function () {
  try { await api("POST", "/browser/stop", {}); toast("浏览器已停止"); renderPage("sources"); }
  catch (e) { toast(e.message); }
};
window.browserWipe = function () {
  openModal(`
    <div class="modal-head"><h3>删除隔离 Profile</h3><button class="modal-close" onclick="closeModal()">×</button></div>
    <p class="note">将删除隔离浏览器 Profile 目录,其中保存的平台登录状态会被清除。此操作不可恢复。</p>
    <div class="modal-actions">
      <button class="btn btn-secondary" onclick="closeModal()">取消</button>
      <button class="btn btn-danger" id="wipeConfirm">确认删除</button>
    </div>`);
  document.getElementById("wipeConfirm").onclick = async () => {
    try { await api("POST", "/browser/profile/remove", {}); closeModal(); toast("Profile 已删除"); renderPage("sources"); }
    catch (e) { toast(e.message); }
  };
};
window.browserTargets = async function () {
  try {
    const ts = await api("GET", "/browser/targets");
    openModal(`
      <div class="modal-head"><h3>隔离浏览器标签页</h3><button class="modal-close" onclick="closeModal()">×</button></div>
      ${ts.map((t) => `<div class="list-row"><div><strong>${esc(t.title || "空白页")}</strong><div class="note">${esc(t.url || "")}</div></div></div>`).join("") || '<p class="note">无标签页</p>'}
      <div class="modal-actions"><button class="btn btn-secondary" onclick="closeModal()">关闭</button></div>`);
  } catch (e) { toast(e.message); }
};
window.connectSource = async function (code) {
  if (!code) { toast("来源代码缺失"); return; }
  try {
    const r = await api("POST", "/source-connections", { source_code: code, mode: "manual" });
    toast(`已建立可审计的连接记录: ${r.source}(${r.status})`);
    renderPage("sources");
  } catch (e) { toast(e.message); }
};
window.revokeConn = async function (id) {
  try { await api("POST", `/source-connections/${id}/revoke`); toast("已撤销;相关任务已停止"); renderPage("sources"); }
  catch (e) { toast(e.message); }
};

// ---------- 设置与隐私(原型结构 + AI 配置) ----------
async function renderSettings() {
  const body = document.getElementById("pageBody");
  const [me, ai] = await Promise.all([
    api("GET", "/me").catch(() => ({})),
    api("GET", "/ai/config").catch(() => ({})),
  ]);
  const sys = me.system || {};
  const okRow = (label, val, ok) => `
    <div class="settings-row">
      <div><strong>${esc(label)}</strong></div>
      <span class="${ok ? "system-ok" : "system-bad"}">${esc(val)}</span>
    </div>`;
  body.innerHTML = `
    <div class="card panel" style="margin-bottom:16px">
      <div class="panel-head">
        <h3>AI 模型配置</h3>
        ${ai.enabled ? '<span class="tag green">已启用</span>' : '<span class="tag gray">未启用(使用内置规则引擎)</span>'}
      </div>
      <div class="note" style="margin-bottom:12px">兼容 OpenAI 接口(/chat/completions):可配置 DeepSeek、通义、OpenAI 或本地 ollama 等。API Key 仅保存在本机(混淆存储),不进日志与审计、不上传任何第三方;AI 只接收完成任务所需的最少字段。</div>
      <div class="field-grid">
        <div class="field" style="grid-column:span 2">
          <label for="aiBaseUrl">API 地址</label>
          <input type="text" id="aiBaseUrl" placeholder="https://api.deepseek.com/v1" value="${esc(ai.base_url || "")}"/>
        </div>
        <div class="field">
          <label for="aiModel">模型名</label>
          <input type="text" id="aiModel" placeholder="deepseek-chat" value="${esc(ai.model || "")}"/>
        </div>
        <div class="field" style="grid-column:span 2">
          <label for="aiKey">API Key</label>
          <input id="aiKey" type="password" placeholder="${ai.has_api_key ? "已保存,留空则沿用" : "仅保存在本机"}"/>
        </div>
        <div class="field">
          <label for="aiTemp">温度</label>
          <input id="aiTemp" type="number" step="0.1" min="0" max="2" value="${ai.temperature ?? 0.3}"/>
        </div>
      </div>
      <div class="row-actions">
        <label class="checkline">
          <input type="checkbox" id="aiEnabled" ${ai.enabled ? "checked" : ""}/> 启用 AI 增强(简历解析 / 匹配解释 / Agent)
        </label>
        <button class="btn btn-primary btn-sm" id="aiSave" style="margin-left:auto">保存配置</button>
        <button class="btn btn-secondary btn-sm" id="aiTest">测试连接</button>
      </div>
      <div id="aiTestResult" style="margin-top:10px">${ai.last_test_at ? `<span class="note">上次测试: ${esc(ai.last_test_at)} · ${ai.last_test_ok ? '<span class="system-ok">成功</span>' : '<span class="system-bad">失败</span>'}</span>` : ""}</div>
    </div>
    <div class="two-col">
      <section class="card panel">
        <div class="panel-head"><h3>系统自检</h3><span class="tag ${sys.ok ? "green" : "red"}">${sys.ok ? "全部通过" : "存在异常"}</span></div>
        ${okRow("SQLite journal_mode (WAL)", sys.journal_mode || "-", sys.journal_mode === "wal")}
        ${okRow("foreign_keys", sys.foreign_keys ? "ON" : "OFF", !!sys.foreign_keys)}
        ${okRow("busy_timeout", `${sys.busy_timeout_ms || "-"} ms`, true)}
        ${okRow("SQLite 版本", sys.sqlite_version || "-", true)}
        ${okRow("FTS5 全文检索", sys.fts5 ? "可用" : "不可用(回退 LIKE)", !!sys.fts5)}
        ${okRow("数据目录可写", sys.data_dir_writable ? "是" : "否", !!sys.data_dir_writable)}
        ${okRow("运行模式", "本地单实例 · --workers 1", true)}
      </section>
      <aside class="card panel">
        <div class="panel-head"><h3>隐私与数据控制</h3></div>
        <div class="task-item"><span class="task-check">✓</span><div><strong>不保存第三方 Cookie / 密码</strong><small>产品没有 Cookie 输入与上传功能</small></div></div>
        <div class="task-item"><span class="task-check">✓</span><div><strong>连接可随时撤销</strong><small>每个数据源独立授权与撤销</small></div></div>
        <div class="task-item"><span class="task-check">✓</span><div><strong>日志与模型上下文脱敏</strong><small>敏感凭证不进入日志/审计/模型</small></div></div>
        <div class="detail-actions">
          <a class="btn btn-secondary btn-sm" href="/api/v1/export/me" download>导出我的数据</a>
          <button class="btn btn-secondary btn-sm" id="wipeBtn">删除全部数据</button>
        </div>
        <p class="note">删除需要输入 DELETE 二次确认;业务数据与附件目录一并清空(不含程序文件)。</p>
      </aside>
    </div>`;
  document.getElementById("aiSave").onclick = async () => {
    try {
      await api("POST", "/ai/config", {
        base_url: document.getElementById("aiBaseUrl").value.trim(),
        model: document.getElementById("aiModel").value.trim(),
        api_key: document.getElementById("aiKey").value.trim() || null,
        temperature: Number(document.getElementById("aiTemp").value) || 0.3,
        enabled: document.getElementById("aiEnabled").checked,
      });
      toast("AI 配置已保存");
      renderPage("settings");
    } catch (e) { toast(e.message); }
  };
  document.getElementById("aiTest").onclick = async () => {
    const box = document.getElementById("aiTestResult");
    box.innerHTML = '<span class="note">测试中…</span>';
    try {
      const r = await api("POST", "/ai/test", {});
      box.innerHTML = `<span class="${r.ok ? "system-ok" : "system-bad"}">${r.ok ? "✓ 连接成功" : "✕ 失败: " + esc(r.detail)}</span>`;
    } catch (e) { box.innerHTML = `<span class="system-bad">✕ ${esc(e.message)}</span>`; }
  };
  document.getElementById("wipeBtn").onclick = async () => {
    openModal(`
      <div class="modal-head"><h3>删除全部本地数据</h3><button class="modal-close" onclick="closeModal()">×</button></div>
      <p class="note">此操作不可恢复:画像、简历、岗位、投递、审计等业务数据与附件将一并清空(不含程序文件)。请输入 DELETE 确认。</p>
      <div class="field"><input type="text" id="wipeInput" placeholder="输入 DELETE"/></div>
      <div class="modal-actions">
        <button class="btn btn-secondary" onclick="closeModal()">取消</button>
        <button class="btn btn-danger" id="wipeGo">执行删除</button>
      </div>`);
    document.getElementById("wipeGo").onclick = async () => {
      const c = document.getElementById("wipeInput").value.trim();
      if (c !== "DELETE") { toast("请输入 DELETE"); return; }
      try { const r = await api("POST", "/data/delete-all", { confirm: c }); closeModal(); toast(r.message || "已删除"); setTimeout(() => location.reload(), 1200); }
      catch (e) { toast(e.message); }
    };
  };
}

// ================= V1.3 新增页面 =================

// ---------- 市场洞察 ----------
async function renderMarket() {
  const body = document.getElementById("pageBody");
  body.innerHTML = `
    <div class="card panel" style="margin-bottom:var(--s4)">
      <div class="filterbar" style="margin-bottom:0">
        <label class="micro" for="mkPersona">职业类型</label>
        <select id="mkPersona" style="width:120px"><option value="white_collar">白领</option><option value="blue_collar">蓝领</option></select>
        <label class="micro" for="mkRegion">城市</label>
        <input type="text" id="mkRegion" placeholder="可选,如 深圳" style="width:150px;flex:none"/>
        <label class="micro" for="mkWindow">观察周期</label>
        <select id="mkWindow" style="width:110px"><option value="30">近 30 天</option><option value="90">近 90 天</option><option value="180">近 180 天</option><option value="365">近一年</option></select>
        <button class="btn btn-primary btn-sm" id="mkGo" style="margin-left:auto">查询</button>
      </div>
    </div>
    <div id="mkBody"><div class="empty-state">加载中…</div></div>`;
  const load = async () => {
    const persona = document.getElementById("mkPersona").value;
    const region = document.getElementById("mkRegion").value.trim();
    const days = document.getElementById("mkWindow").value;
    const [ov, tr, mine] = await Promise.all([
      api("GET", `/market/overview?persona=${persona}&window_days=${days}${region ? `&region=${encodeURIComponent(region)}` : ""}`),
      api("GET", `/market/skills?persona=${persona}&window_days=${days}${region ? `&region=${encodeURIComponent(region)}` : ""}`),
      api("GET", "/career/skills").catch(() => []),
    ]);
    const s = ov.sample;
    const SAMPLE_MIN = 200;                       // 低于这个量,任何排名都不可当结论
    const lowSample = (s.job_count || 0) < SAMPLE_MIN;
    const sigTag = ov.signal_level === "trend_candidate"
      ? '<span class="tag green">趋势候选</span>'
      : '<span class="tag yellow">观察信号</span>';
    const unit = (ov.salary.periods || []).length === 1
      ? { day: "元/天", month: "元/月", year: "元/年", hour: "元/时", piece: "元/件" }[ov.salary.periods[0]] || ""
      : "";
    const salaryText = ov.salary.min_observed != null
      ? `${ov.salary.min_observed}~${ov.salary.max_observed} ${unit}`.trim()
      : "—";
    const sigLabel = (x) => ({ rising: ["上升", "green"], falling: ["下降", "red"], stable: ["平稳", "blue"],
                               observation: ["观察", "yellow"], insufficient_sample: ["样本不足", "gray"] }[x] || [x, "gray"]);
    document.getElementById("mkBody").innerHTML = `
      <div class="stat-grid">
        <div class="card stat-card"><div class="stat-top">岗位样本 ${sigTag}</div><div class="stat-number">${s.job_count}</div><div class="stat-foot">${esc(ov.window.start.slice(0,10))} ~ ${esc(ov.window.end.slice(0,10))}</div></div>
        <div class="card stat-card"><div class="stat-top">去重企业</div><div class="stat-number">${s.unique_employers}</div><div class="stat-foot">按内容指纹去重</div></div>
        <div class="card stat-card"><div class="stat-top">独立来源</div><div class="stat-number">${s.unique_sources}</div><div class="stat-foot">${esc(Object.entries(s.source_distribution).map(([k,v]) => `${k} ${v}`).join(" · ") || "—")}</div></div>
        <div class="card stat-card"><div class="stat-top">薪资观察</div><div class="stat-number" style="font-size:19px">${esc(salaryText)}</div><div class="stat-foot">${esc(ov.salary.note)}</div></div>
      </div>

      <div class="card panel" style="margin-bottom:var(--s4)">
        <div class="panel-head"><h3>最常被要求的技能</h3>
          <span class="micro">${lowSample ? `样本 ${s.job_count} 条,低于 ${SAMPLE_MIN},仅作参考` : "按提及岗位数排序 · 前 5"}</span></div>
        ${lowSample ? `<div class="source-status-note">当前样本 ${s.job_count} 条(单平台、单日)。下面的排序只反映你采集到的岗位,<b>不代表市场排名</b>;样本 ≥ ${SAMPLE_MIN} 条后再看趋势。</div>` : ""}
        ${(() => {
          const own = new Set((mine || []).map((m) => String(m.canonical_name || "").toLowerCase()));
          const top = (tr.skills || []).slice(0, 5);
          if (!top.length) return '<p class="note">样本不足,暂不展示。</p>';
          const missing = top.filter((t) => !own.has(String(t.skill_name || "").toLowerCase()));
          return `<div class="skill-rank">${top.map((t, i) => `
            <div class="skill-rank-row">
              <span class="rank">${i + 1}</span>
              <div class="bar-wrap">
                <div class="bar" style="width:${Math.max(6, Math.round((t.mention_rate || 0) * 100))}%"></div>
                <span class="bar-label">${esc(t.skill_name)} <b>${esc(t.mention_rate_display || "")}</b>${own.has(String(t.skill_name || "").toLowerCase()) ? ' <span class="tag green">已有</span>' : ""}</span>
              </div>
            </div>`).join("")}</div>
            <div class="source-status-note">前 ${top.length} 个里你已录入 ${top.length - missing.length} 个${missing.length ? `,还缺 ${esc(missing.slice(0, 4).map((x) => x.skill_name).join("、"))}` : ";这些就是简历里最该突出的关键词。"}</div>`;
        })()}
      </div>

      <div class="card panel" style="margin-bottom:var(--s4)">
        <div class="panel-head"><h3>样本口径与局限</h3><span class="micro">每条结论必读</span></div>
        <div class="point-list">
          ${ov.limitations.map((l) => `<div class="point"><span class="mark">·</span><span>${esc(l)}</span></div>`).join("")}
        </div>
        <div class="micro" style="margin-top:var(--s3)">地区分布:${esc(Object.entries(s.region_distribution).map(([k,v]) => `${k} ${v}`).join(" · ") || "—")}</div>
      </div>

      <div class="card panel">
        <div class="panel-head">
          <h3>技能需求信号</h3>
          <span class="micro">提及岗位数 / 有效样本</span>
        </div>
        ${tr.skills.length ? `<div class="trend-list">${tr.skills.map((sk) => {
          const [label, tone] = sigLabel(sk.trend_signal);
          return `
          <article class="trend-item">
            <div class="trend-item-top">
              <div><strong>${esc(sk.skill_name)}</strong>
                <p>提及 ${esc(sk.mention_rate_display)} · 企业覆盖 ${esc(sk.employer_coverage)} · 来源 ${sk.source_count} 类 · 置信 ${esc(sk.confidence)}${sk.period_change != null ? ` · 环比 ${sk.period_change > 0 ? "+" : ""}${sk.period_change}` : ""}</p>
              </div>
              <span class="tag ${tone}">${label}</span>
            </div>
            <div class="trend-meter"><span style="width:${Math.round(sk.mention_rate * 100)}%"></span></div>
          </article>`;
        }).join("")}</div>` : '<div class="empty-state">当前筛选下没有技能信号。样本不足时不会显示强趋势结论。</div>'}
        <p class="micro" style="margin-top:var(--s3)">${esc(tr.limitations.join(" "))}</p>
      </div>`;
  };
  document.getElementById("mkGo").onclick = load;
  await load();
}

/** 技能录入/修正弹窗(建议词取自简历解析,支持一键批量导入) */
async function openSkillModal(prefill) {
  const sug = await api("GET", "/resume/suggestions").catch(() => ({ available: false }));
  const names = sug.available ? [...new Set([...(sug.skills || []), ...(sug.certificates || [])])] : [];
  openModal(`
    <div class="modal-head"><h3>${prefill ? "修正技能" : "添加技能"}</h3><button class="modal-close" onclick="closeModal()">×</button></div>
    ${sug.available ? `<div class="callout" style="margin-bottom:var(--s3)">
        <strong>技能可从简历直接导入</strong>
        <div class="micro" style="margin-top:4px">来源:${esc(sug.source.resume_name)} · 识别到 ${names.length} 项</div>
        ${names.length ? `<button class="btn btn-primary btn-sm" id="csBulkImport" style="margin-top:8px">导入全部 ${names.length} 项</button>` : ""}
      </div>`
      : '<p class="note">还没有已解析的简历;上传简历后可一键导入技能。</p>'}
    <div class="field"><label for="csSkill">技能名(标准名或别名)</label>
      <input type="text" id="csSkill" value="${esc(prefill || "")}" list="csSkillList" placeholder="例如:电工 / Python / 低压电工证"/>
      ${names.length ? `<datalist id="csSkillList">${names.map((n) => `<option value="${esc(n)}"></option>`).join("")}</datalist>` : ""}
    </div>
    <div class="two-col">
      <div class="field"><label for="csLevel">熟练度自评(1-5)</label><input id="csLevel" type="number" min="1" max="5" value="3"/></div>
      <div class="field"><label for="csStatus">状态</label><select id="csStatus"><option value="user_claimed">用户自述</option><option value="confirmed_with_evidence">已确认有材料</option><option value="pending_verification">待核验</option><option value="learning">学习中</option></select></div>
    </div>
    <p class="note">自述状态不会作为已验证事实写入简历;有独立材料并确认后才会升级。</p>
    <div class="modal-actions"><button class="btn btn-secondary" onclick="closeModal()">取消</button><button class="btn btn-primary" id="csSave">保存</button></div>`);
  document.getElementById("csSave").onclick = async () => {
    try {
      await api("POST", "/career/skills", { skill: document.getElementById("csSkill").value.trim(),
        self_level: Number(document.getElementById("csLevel").value), status: document.getElementById("csStatus").value });
      closeModal(); toast("已保存"); renderPage("career");
    } catch (e) { toast(e.message); }
  };
  const bulk = document.getElementById("csBulkImport");
  if (bulk) bulk.onclick = async () => {
    bulk.disabled = true;
    try {
      const r = await api("POST", "/career/skills/import-from-resume", {});
      closeModal();
      toast(`已导入 ${r.created.length} 项${r.skipped.length ? `(跳过已存 ${r.skipped.length})` : ""}${r.unmatched.length ? `;词典未收录:${r.unmatched.join("、")}` : ""}`);
      renderPage("career");
    } catch (e) { toast(e.message); bulk.disabled = false; }
  };
}
window.editSkill = (name) => openSkillModal(name);

/** 从简历批量导入技能(竞争力页入口) */
window.importSkillsFromResume = async function () {
  try {
    const r = await api("POST", "/career/skills/import-from-resume", {});
    toast(r.note || "已导入");
    renderPage("career");
  } catch (e) { toast(e.message); }
};

/** 从简历批量导入职业事实(简历工坊入口) */
window.importFactsFromResume = async function () {
  try {
    const r = await api("POST", "/resume/facts/import-from-resume", {});
    openModal(`
      <div class="modal-head"><h3>从简历导入事实</h3><button class="modal-close" onclick="closeModal()">×</button></div>
      <div class="callout" style="margin-bottom:var(--s3)"><strong>${esc(r.note)}</strong>
        <div class="micro" style="margin-top:4px">来源:${esc(r.source.resume_name)} · 新导入 ${r.created.length} 条 · 已存在 ${r.skipped.length} 条</div></div>
      ${r.created.length ? `<div class="point-list">${r.created.map((f) => `
        <div class="point"><span class="mark">·</span><span><b>${esc(LABELS.fact_type[f.fact_type] || f.fact_type)}</b> ${esc(f.content)}</span></div>`).join("")}</div>`
        : '<div class="empty-state">没有新的事实可导入。</div>'}
      <div class="modal-actions"><button class="btn btn-primary" onclick="closeModal();renderPage('workshop')">去逐条确认</button></div>`);
  } catch (e) { toast(e.message); }
};

// ---------- 我的竞争力 ----------
async function renderCareer() {
  const body = document.getElementById("pageBody");
  body.innerHTML = `
    <div class="page-actions" style="margin-bottom:14px">
      <button class="btn btn-primary btn-sm" id="csImportSkills">从简历导入技能</button>
      <button class="btn btn-quiet btn-sm" onclick="openProfileModal()">看简历档案</button>
      <button class="btn btn-secondary btn-sm" id="csAdd">＋ 添加单个技能</button>
      <button class="btn btn-secondary btn-sm" id="csEvidence">+ 添加证据</button>
      <button class="btn btn-primary btn-sm" id="csGap">▶ 对目标岗位做差距分析</button>
    </div>
    <div id="csBody"><p class="note">加载中…</p></div>`;
  const load = async () => {
    const [skills, summary, mk, run] = await Promise.all([
      api("GET", "/career/skills"), api("GET", "/career/profile"),
      api("GET", "/market/skills?window_days=30&limit=10&relevant=1").catch(() => ({ skills: [] })),
      api("GET", "/analysis/latest").catch(() => null),
    ]);
    const statusTag = (k) => {
      const [text, tone] = LABELS.skill_status[k] || [k, "gray"];
      return `<span class="tag ${tone}">${esc(text)}</span>`;
    };
    // ---- 评估优先:先给结论和分数,技能清单只是明细 ----
    const topMk = (mk.skills || []).slice(0, 10);
    const own = new Set(skills.map((x) => String(x.canonical_name || "").toLowerCase()));
    const covered = topMk.filter((x) => own.has(String(x.skill_name || "").toLowerCase()));
    const missing = topMk.filter((x) => !own.has(String(x.skill_name || "").toLowerCase()));
    const coveragePct = topMk.length ? Math.round(covered.length / topMk.length * 100) : 0;
    const withEvidence = skills.filter((x) => (x.verified_count || 0) > 0).length;
    const evidPct = skills.length ? Math.round(withEvidence / skills.length * 100) : 0;
    // /analysis/latest 返回 {run:{...}},不是 run 本身 —— 取错就永远是 0/0
    const runObj = (run && (run.run || run)) || {};
    const sm = runObj.summary || {};
    const hitPct = sm.matched ? Math.round((sm.hard_passed || 0) / sm.matched * 100) : 0;
    const verdict = !skills.length
      ? "还没有技能记录:先点上面「从简历导入技能」,再回来做评估。"
      : `你的背景覆盖了市场最常要求的 ${covered.length}/${topMk.length} 项技能;`
        + (missing.length ? `还缺 ${missing.slice(0, 3).map((x) => x.skill_name).join("、")}。` : "关键项都齐了。")
        + (withEvidence ? `其中 ${withEvidence} 项有可核验证据。` : "目前没有任何可核验证据,投递前先把最核心的 3 项补上材料。");
    document.getElementById("csBody").innerHTML = `
      <div class="card panel" style="margin-bottom:var(--s4)">
        <div class="panel-head"><h3>评估结论</h3>
          <span class="micro">口径:你的简历 + 已录入技能 + 近 30 天市场样本</span></div>
        <p class="career-verdict">${esc(verdict)}</p>
        <div class="stat-grid" style="margin:var(--s3) 0 0">
          <div class="card stat-card"><div class="stat-top">市场覆盖</div>
            <div class="stat-number">${coveragePct}%</div>
            <div class="stat-foot">市场 TOP10 技能你已具备 ${covered.length}/${topMk.length}</div></div>
          <div class="card stat-card"><div class="stat-top">证据强度</div>
            <div class="stat-number">${evidPct}%</div>
            <div class="stat-foot">${withEvidence}/${skills.length} 项技能有可核验材料</div></div>
          <div class="card stat-card"><div class="stat-top">岗位命中</div>
            <div class="stat-number">${hitPct}%</div>
            <div class="stat-foot">${sm.hard_passed || 0}/${sm.matched || 0} 个岗位硬条件通过</div></div>
        </div>
        ${missing.length ? `<div class="career-gaps" style="margin-top:var(--s3)">
          <div class="micro" style="margin-bottom:6px">先补这三项(按市场需求排序)</div>
          ${missing.slice(0, 3).map((x) => `
            <div class="list-row"><span>${esc(x.skill_name)}</span>
              <span class="note">${esc(x.mention_rate_display || "")} 岗位要求</span></div>`).join("")}
          <button class="btn btn-primary btn-sm" style="margin-top:10px"
            onclick="renderPage('growth')">按这个缺口生成学习计划</button>
        </div>` : ""}
      </div>
      <div class="micro" style="margin:0 0 8px">技能明细(${skills.length} 项,评估见上)</div>
      <div class="two-col">
        <div class="card panel">
          <div class="panel-head">
            <h3>技能档案 <span class="micro" style="margin-left:6px">自评不等于可引用事实</span></h3>
            <span class="micro">${skills.length} 项</span>
          </div>
          ${skills.length ? skills.map((s) => `
            <div class="list-row">
              <div style="min-width:0">
                <div class="job-title-line"><strong>${esc(s.canonical_name)}</strong> ${statusTag(s.status)}</div>
                <div class="job-meta">
                  <span>熟练度 ${s.self_level ?? "—"}/5</span>
                  <span>证据 ${s.evidence_count} · 已验证 ${s.verified_count}</span>
                  <span>${esc({ tech: "技术", tool: "工具", soft: "通用能力", domain: "行业知识", cert: "证书" }[s.category] || s.category || "")}</span>
                </div>
              </div>
              <button class="btn btn-quiet btn-sm" onclick="editSkill('${esc(s.canonical_name)}')">修正</button>
            </div>`).join("") : '<div class="empty-state">暂无技能记录。可从简历解析结果或手动添加。</div>'}
        </div>
        <div>
          <div class="card panel" style="margin-bottom:14px">
            <h3>竞争力总览</h3>
            <div class="list-row"><span>技能总数</span><strong>${summary.skills_total}</strong></div>
            <div class="list-row"><span>证据总数 / 已验证</span><strong>${summary.evidence_total} / ${summary.evidence_verified}</strong></div>
            <div class="list-row"><span>状态分布</span><span class="note">${(() => {
            const label = { material_confirmed: "材料支持已确认", user_claimed: "用户自述",
                            pending_verification: "待核验", learning: "学习中", rejected: "已拒绝" };
            return Object.entries(summary.status_distribution || {})
              .map(([k, v]) => (label[k] || k) + " " + v).join(" · ") || "—";
          })()}</span></div>
          ${summary.evidence_total === 0 ? '<div class="note" style="margin-top:6px">还没有任何证据。先给最想写的 3 个技能各补一条(项目或工作经历),简历里才敢写"熟练"。</div>' : ""}
            <p class="note">${esc(summary.note)}</p>
          </div>
        </div>
      </div>`;
  };
  document.getElementById("csImportSkills").onclick = () => importSkillsFromResume();
  document.getElementById("csAdd").onclick = () => openSkillModal();
  document.getElementById("csEvidence").onclick = () => {
    openModal(`
      <div class="modal-head"><h3>添加技能证据</h3><button class="modal-close" onclick="closeModal()">×</button></div>
      <div class="field"><label>关联技能(可选)</label><input type="text" id="evSkill" placeholder="例如:低压电工证"/></div>
      <div class="field"><label>证据类型</label><select id="evType"><option value="project">项目</option><option value="work">工作经历</option><option value="certificate">证书</option><option value="file">文件</option><option value="user_statement">自述</option></select></div>
      <div class="field"><label>标题 *</label><input type="text" id="evTitle"/></div>
      <div class="field"><label>说明</label><textarea id="evDesc" placeholder="应用场景、时间、结果(不写无依据数字)"></textarea></div>
      <label class="checkline" style="display:flex"><input type="checkbox" id="evConfirm"/> 我确认此证据材料真实(证书/文件类勾选后标记为已验证)</label>
      <div class="modal-actions"><button class="btn btn-secondary" onclick="closeModal()">取消</button><button class="btn btn-primary" id="evSave">保存</button></div>`);
    document.getElementById("evSave").onclick = async () => {
      try {
        await api("POST", "/career/evidence", { skill: document.getElementById("evSkill").value.trim() || null,
          evidence_type: document.getElementById("evType").value, title: document.getElementById("evTitle").value,
          description: document.getElementById("evDesc").value, user_confirmed: document.getElementById("evConfirm").checked });
        closeModal(); toast("证据已保存"); load();
      } catch (e) { toast(e.message); }
    };
  };
  document.getElementById("csGap").onclick = () => {
    api("GET", "/jobs?limit=100").then((jobs) => {
      openModal(`
        <div class="modal-head"><h3>选择目标岗位做差距分析</h3><button class="modal-close" onclick="closeModal()">×</button></div>
        <div style="max-height:340px;overflow:auto">${jobs.map((j) => `
          <div class="list-row"><div><strong>${esc(j.title)}</strong> <div class="note">${esc(j.company_name || "")} · ${esc(j.location.city || "")}</div></div>
          <button class="btn btn-primary btn-sm" onclick="runGap('${j.id}')">分析</button></div>`).join("") || '<p class="note">岗位库为空</p>'}</div>`);
    });
  };
  await load();
}
window.runGap = async function (jobId) {
  try {
    closeModal();
    const g = await api("POST", "/career/gap-analysis", { job_id: jobId });
    openModal(`
      <div class="modal-head"><h3>差距分析 · ${esc(g.target_job.title)}</h3><button class="modal-close" onclick="closeModal()">×</button></div>
      <div style="display:flex;align-items:center;gap:12px;margin-bottom:10px">
        <span class="score-pill ${g.readiness_score >= 70 ? "" : g.readiness_score >= 40 ? "mid" : "fail"}" style="font-size:15px">准备度 ${g.readiness_score}%</span>
        <span class="note">置信 ${esc(g.confidence)} · ${esc(g.readiness_note)}</span>
      </div>
      <div class="card panel" style="margin-bottom:10px"><h3>命中能力</h3>${g.matched.length ? g.matched.map((m) => `<div class="note">· ${esc(m.skill)}(${esc(m.my_status)}, 证据 ${m.evidence_count})</div>`).join("") : '<p class="note">无</p>'}</div>
      <div class="card panel" style="margin-bottom:var(--s3)"><h3>缺口(附映射依据)</h3>${g.gaps.length ? g.gaps.map((m) => `<div class="note">· <strong>${esc(m.skill)}</strong>: ${esc(m.note || "")}<br/><span style="color:#a5adbd">${esc(m.mapping_basis || "")}</span></div>`).join("") : '<p class="note">无</p>'}</div>
      ${g.transferable.length ? `<div class="card panel" style="margin-bottom:10px"><h3>可迁移能力</h3>${g.transferable.map((m) => `<div class="note">· ${esc(m.skill)}(证据 ${m.evidence_count};需说明原始场景)</div>`).join("")}</div>` : ""}
      <div class="modal-actions"><button class="btn btn-secondary" onclick="closeModal()">关闭</button><button class="btn btn-primary" onclick="growthFromGap('${g.analysis_id}')">生成成长计划草稿</button></div>`);
  } catch (e) { toast(e.message); }
};
window.growthFromGap = async function (gapId) {
  try {
    const d = await api("POST", "/growth/plans", { from_gap_analysis_id: gapId, confirm: false });
    const ms = d.draft.milestones || [];
    openModal(`
      <div class="modal-head"><h3>成长计划草稿(确认后保存)</h3><button class="modal-close" onclick="closeModal()">×</button></div>
      ${ms.map((m) => `<div class="card panel" style="margin-bottom:8px"><strong>${esc(m.title)}</strong>
        <div class="note">依据: ${esc(m.rationale || "")}</div>
        <div class="note">交付物: ${esc(m.deliverable)}</div>
        <div class="note">验收标准: ${esc(m.acceptance_criteria)}(待补充)</div></div>`).join("")}
      <p class="note">学习≠掌握:任务必须有可验收产出;完成由你确认。</p>
      <div class="modal-actions"><button class="btn btn-secondary" onclick="closeModal()">再想想</button><button class="btn btn-primary" id="gpConfirm">确认保存</button></div>`);
    document.getElementById("gpConfirm").onclick = async () => {
      try {
        await api("POST", "/growth/plans", { from_gap_analysis_id: gapId, confirm: true });
        closeModal(); toast("成长计划已保存"); renderPage("growth");
      } catch (e) { toast(e.message); }
    };
  } catch (e) { toast(e.message); }
};

// ---------- 成长计划 ----------
async function renderGrowth() {
  const body = document.getElementById("pageBody");
  const plans = await api("GET", "/growth/plans").catch(() => []);
  const allMs = plans.flatMap((p) => p.milestones || []);
  const done = allMs.filter((m) => m.status === "done").length;
  const pct = allMs.length ? Math.round(done / allMs.length * 100) : 0;
  const overdue = allMs.filter((m) => m.overdue).length;
  const noDue = allMs.filter((m) => !m.due_date && m.status !== "done").length;
  body.innerHTML = `
    <div class="card panel" style="margin-bottom:var(--s4)">
      <div class="panel-head"><h3>按市场缺口生成</h3><span class="micro">结合岗位需求与你的现状</span></div>
      <p class="note" style="margin-bottom:10px">取近 30 天岗位真实要求的技能,减去你已录入的技能,每条任务都带"为什么学"的依据。</p>
      <div class="row-actions"><button class="btn btn-primary btn-sm" id="gpMarket">生成学习计划</button></div>
      <div id="gpMarketBox" style="margin-top:10px"></div>
    </div>
    <div class="notice-box"><strong>成长建议不是培训广告:</strong>优先选择与目标岗位真实要求相关、投入成本可承受、能产出项目或能力证据的任务。学习记录不等于技能掌握,完成只能由你确认。</div>
    <div class="stat-grid">
      <div class="card stat-card"><div class="stat-top">成长任务</div><div class="stat-number">${allMs.length}</div><div class="stat-foot">来自 ${plans.length} 个计划</div></div>
      <div class="card stat-card"><div class="stat-top">已完成</div><div class="stat-number">${done}</div><div class="stat-foot">均由用户确认</div></div>
      <div class="card stat-card"><div class="stat-top">路径进度</div><div class="stat-number">${pct}%</div><div class="stat-foot"><div class="progress-track" style="margin-top:6px"><div class="progress-fill" style="width:${pct}%"></div></div></div></div>
      <div class="card stat-card"><div class="stat-top">逾期任务</div><div class="stat-number">${overdue}</div><div class="stat-foot">${overdue ? "已过目标日期,建议改期或拆分" : "暂无逾期"}${noDue ? ` · ${noDue} 项未设日期` : ""}</div></div>
    </div>
    <div class="row-actions" style="margin-bottom:var(--s4)">
      <button class="btn btn-primary btn-sm" id="gpNew">＋ 手动新建计划</button>
      <button class="btn btn-secondary btn-sm" onclick="renderPage('career')">从能力缺口生成</button>
    </div>
    ${plans.length ? plans.map((p) => `
      <div class="card panel" style="margin-bottom:var(--s4)">
        <div class="panel-head">
          <h3>${esc(p.title)} <span class="tag ${p.status === "archived" ? "gray" : "green"}" style="margin-left:6px">${p.status === "archived" ? "已归档" : "进行中"}</span></h3>
          ${p.target_role_name ? `<span class="micro">目标 ${esc(p.target_role_name)}</span>` : ""}
        </div>
        ${p.milestones.map((m) => `
          <div class="settings-row">
            <div style="min-width:0">
              <div class="job-title-line">
                <strong>${esc(m.title)}</strong>
                <span class="tag ${m.status === "done" ? "green" : m.status === "doing" ? "blue" : m.status === "blocked" ? "red" : "gray"}">${esc(LABELS.milestone_status[m.status] || m.status)}</span>
                ${m.overdue ? '<span class="tag red">已逾期</span>' : ""}
              </div>
              <div class="job-meta"><span>交付物 ${esc(m.deliverable)}</span></div>
              <div class="job-meta">${m.due_date ? `<span${m.overdue ? ' class="text-danger"' : ""}>目标 ${esc(m.due_date)}</span>` : '<span class="micro">未设目标日期</span>'}<span>验收 ${esc(m.acceptance_criteria || "—")}</span><span>预计投入 ${esc(m.estimated_effort || "—")}</span>${m.completed_at ? `<span>完成于 ${fmtTime(m.completed_at)}</span>` : ""}</div>
              ${m.rationale ? `<div class="micro" style="margin-top:4px">${esc(m.rationale)}</div>` : ""}
            </div>
            <div class="row-actions">
              <button class="btn btn-quiet btn-sm" onclick="msEdit('${m.id}')">改一改</button>
              ${m.status !== "done" ? `
                                                <button class="btn btn-primary btn-sm" onclick="msDone('${m.id}')">做完了</button>` : `
                <button class="btn btn-primary btn-sm" onclick="msHarvest('${m.id}')">写进简历</button>`}
            </div>
          </div>`).join("")}
      </div>`).join("") : '<div class="card panel"><div class="empty-state">暂无成长计划。可从「我的竞争力」的差距分析一键生成,或手动新建。</div></div>'}`;
  document.getElementById("gpMarket").onclick = async (e) => {
    const btn = e.currentTarget;
    const box = document.getElementById("gpMarketBox");
    btn.disabled = true; btn.textContent = "生成中…";
    try {
      const r = await api("POST", "/growth/plans/from-market", {});
      if (r.ready) { box.innerHTML = `<p class="note">${esc(r.note || "")}</p>`; return; }
      const d = r.draft || {};
      box.innerHTML = `<div class="jd-body">
          <h4 class="jd-head">将要生成 ${(d.milestones || []).length} 个学习任务</h4>
          <ul class="jd-list">${(d.milestones || []).map((m) => `<li><strong>${esc(m.title)}</strong> — ${esc(m.rationale || "")}</li>`).join("")}</ul>
        </div>
        <button class="btn btn-primary btn-sm" id="gpMarketOk" style="margin-top:8px">确认保存</button>`;
      document.getElementById("gpMarketOk").onclick = async () => {
        try {
          await api("POST", "/growth/plans/from-market", { confirm: true });
          toast("学习计划已保存");
          renderPage("growth");
        } catch (err) { toast(err.message); }
      };
    } catch (err) {
      box.innerHTML = `<p class="note text-danger">${esc(err.message)}</p>`;
    } finally {
      btn.disabled = false; btn.textContent = "生成学习计划";
    }
  };
  document.getElementById("gpNew").onclick = () => {
    openModal(`
      <div class="modal-head"><h3>手动新建成长计划</h3><button class="modal-close" onclick="closeModal()">×</button></div>
      <div class="field"><label>计划名称 *</label><input type="text" id="gpTitle" placeholder="例如:三个月补齐 Agent 产品能力"/></div>
      <div class="field"><label>目标岗位方向(可选)</label><input type="text" id="gpRole"/></div>
      <div class="field"><label>首个任务 *</label><input type="text" id="gmTitle"/></div>
      <div class="field"><label>可验收交付物 *(GP-003)</label><input type="text" id="gmDeliv" placeholder="例如:一个可运行的小项目 + 复盘记录"/></div>
      <div class="field"><label>验收标准</label><input type="text" id="gmAccept" placeholder="如何检查算完成"/></div>
      <div class="field"><label>目标日期(可选)</label><input type="date" id="gmDue"/></div>
      <div class="modal-actions"><button class="btn btn-secondary" onclick="closeModal()">取消</button><button class="btn btn-primary" id="gpSave">创建</button></div>`);
    document.getElementById("gpSave").onclick = async () => {
      try {
        await api("POST", "/growth/plans", { title: document.getElementById("gpTitle").value,
          target_role_name: document.getElementById("gpRole").value || null,
          milestones: [{ title: document.getElementById("gmTitle").value, deliverable: document.getElementById("gmDeliv").value,
            acceptance_criteria: document.getElementById("gmAccept").value || "待补充",
            due_date: document.getElementById("gmDue").value || null }] });
        closeModal(); toast("已创建"); renderPage("growth");
      } catch (e) { toast(e.message); }
    };
  };
}
window.msEdit = async function (id) {
  const plans = await api("GET", "/growth/plans").catch(() => []);
  const m = plans.flatMap((p) => p.milestones || []).find((x) => x.id === id);
  if (!m) { toast("任务不存在,请刷新页面"); return; }
  openModal(`
    <div class="modal-head"><h3>编辑成长任务</h3><button class="modal-close" onclick="closeModal()">×</button></div>
    <div class="field"><label>任务标题 *</label><input type="text" id="meTitle" value="${esc(m.title)}"/></div>
    <div class="field"><label>可验收交付物 *</label><input type="text" id="meDeliv" value="${esc(m.deliverable || "")}"/></div>
    <div class="field"><label>验收标准</label><input type="text" id="meAccept" value="${esc(m.acceptance_criteria === "待补充" ? "" : m.acceptance_criteria || "")}" placeholder="留空则标记为待补充"/></div>
    <div class="field"><label>预计投入</label><input type="text" id="meEffort" value="${esc(m.estimated_effort === "待补充" ? "" : m.estimated_effort || "")}" placeholder="例如:每周 4 小时 × 3 周"/></div>
    <div class="field"><label>目标日期</label><input type="date" id="meDue" value="${esc(m.due_date || "")}"/><div class="micro" style="margin-top:4px">清空表示不设日期;逾期只提示,不会自动改状态。</div></div>
    <div class="modal-actions"><button class="btn btn-secondary" onclick="closeModal()">取消</button><button class="btn btn-primary" id="meSave">保存</button></div>`);
  document.getElementById("meSave").onclick = async () => {
    try {
      await api("PATCH", `/growth/milestones/${id}`, {
        title: document.getElementById("meTitle").value.trim(),
        deliverable: document.getElementById("meDeliv").value.trim(),
        acceptance_criteria: document.getElementById("meAccept").value.trim() || "待补充",
        estimated_effort: document.getElementById("meEffort").value.trim() || "待补充",
        due_date: document.getElementById("meDue").value || "",
      });
      closeModal(); toast("已保存"); renderPage("growth");
    } catch (e) { toast(e.message); }
  };
};

window.msStatus = async function (id, status) {
  try { await api("PATCH", `/growth/milestones/${id}`, { status }); renderPage("growth"); }
  catch (e) { toast(e.message); }
};
window.msDone = function (id) {
  openModal(`
    <div class="modal-head"><h3>确认任务完成</h3><button class="modal-close" onclick="closeModal()">×</button></div>
    <p class="note">请确认交付物已按验收标准完成。完成记录将保存你的确认时间;完成后可把成果沉淀为简历事实(需要你描述与确认,不会自动生成)。</p>
    <div class="modal-actions"><button class="btn btn-secondary" onclick="closeModal()">还没完成</button><button class="btn btn-primary" id="msDoneOk">确认完成</button></div>`);
  document.getElementById("msDoneOk").onclick = async () => {
    try {
      const plans = await api("GET", "/growth/plans").catch(() => []);
      let ms = null;
      for (const p of plans) {
        ms = (p.milestones || []).find((x) => x.id === id) || ms;
      }
      await api("PATCH", `/growth/milestones/${id}`, { status: "done", user_confirmed: true });
      // 闭环:完成任务 -> 记为技能证据 -> 你确认 -> 竞争力和简历才会变。
      // 不接这一步,"做完了"永远只是个状态。
      if (ms) {
        const skill = String(ms.title || "").replace(/^补齐\s*/, "").trim();
        try {
          const ev = await api("POST", "/career/evidence", {
            skill,
            evidence_type: "project",
            title: ms.title,
            description: `${ms.deliverable || ""} · 验收:${ms.acceptance_criteria || ""}`,
            user_confirmed: true,
          });
          if (ev && ev.evidence_id) {
            await api("PATCH", `/career/evidence/${ev.evidence_id}/verify`);
          }
          closeModal();
          toast(`已完成,并记为「${skill}」的可核验证据`);
          renderPage("growth");
          return;
        } catch (e) {
          closeModal();
          toast(`已完成;但记为证据失败:${e.message}`);
          renderPage("growth");
          return;
        }
      }
      closeModal(); toast("已确认完成"); renderPage("growth");
    } catch (e) { toast(e.message); }
  };
};
window.msHarvest = async function (id) {
  // 先取后端按任务起草的草稿(不写库),用户在此基础上改;
  // 此前是直接落库且用户看不到写了什么。
  let suggested = "";
  try {
    const p = await api("POST", `/growth/milestones/${id}/harvest-fact`, { preview: true });
    suggested = p.suggested_content || "";
  } catch (e) { /* 取不到草稿就留空,不阻塞 */ }
  openModal(`
    <div class="modal-head"><h3>写进简历</h3><button class="modal-close" onclick="closeModal()">×</button></div>
    <p class="note">下面是系统按任务内容起草的,请改成你自己的表述(做了什么、何时、职责、结果来源)。
      添加后为「用户自述」状态;补充材料并确认后才可作为确定事实进入简历草稿。</p>
    <div class="field"><textarea id="hfContent" placeholder="例如:独立完成配电箱改造项目(2026-11,负责方案与实施,验收记录见附件)">${esc(suggested)}</textarea></div>
    <label class="checkline" style="display:flex"><input type="checkbox" id="hfMetric"/> 内容包含业绩数字,且我有原始数据依据</label>
    <div class="modal-actions"><button class="btn btn-secondary" onclick="closeModal()">取消</button><button class="btn btn-primary" id="hfSave">添加事实</button></div>`);
  document.getElementById("hfSave").onclick = async () => {
    try {
      await api("POST", `/growth/milestones/${id}/harvest-fact`, { content: document.getElementById("hfContent").value,
        user_attested_metric: document.getElementById("hfMetric").checked });
      closeModal(); toast("事实已添加(用户自述);可在简历工坊中管理"); renderPage("workshop");
    } catch (e) { toast(e.message); }
  };
};

/** 采集渠道的人话标签(不把内部枚举暴露给用户) */
function captureLabel(j) {
  const client = j.capture_client;
  const host = j.capture_host ? `${j.capture_host} · ` : "";
  if (client === "extension") return `${host}浏览器插件采集`;
  if (client === "auto") return `${host}自动采集`;
  if (j.capture_channel === "bookmarklet") {
    return j.capture_host ? `${j.capture_host} · 浏览器采集` : "浏览器采集 · 平台许可待确认";
  }
  if (j.capture_channel === "paste") return "用户粘贴导入";
  if (j.capture_channel === "field_form") return "用户手动填写";
  if (j.source_method === "official_api") return "官方公开数据同步";
  if (j.source_method === "manual_import") return "用户主动导入";
  return j.source_method || "未知来源";
}

// ---------- 业务枚举的中文标签(不把内部枚举值暴露给用户) ----------
const TOOL_LABELS = {
  "job.search": "搜索岗位", "job.match": "计算匹配", "job.import_manual": "导入岗位",
  "job.explain": "解释匹配", "job.feedback": "记录反馈", "job.normalize": "岗位标准化",
  "market.query": "查询市场样本", "market.skill_trends": "查询技能趋势",
  "market.report.create_draft": "生成市场报告草稿",
  "career.profile.get": "读取竞争力档案", "career.gap.analyze": "分析能力差距",
  "growth.plan.create_draft": "生成成长计划草稿", "growth.milestone.update": "更新任务状态",
  "resume.fact.add_draft": "新增职业事实", "resume.tailor_from_facts": "按事实生成简历草稿",
  "resume.claims.validate": "校验简历陈述", "resume.parse": "解析简历", "resume.compare": "比较简历版本",
  "resume.tailor_draft": "定制简历草稿", "profile.get": "读取画像", "profile.update_draft": "更新画像草稿",
  "monitor.create": "创建监测任务", "monitor.pause": "暂停监测",
  "monitor.run_authorized_source": "运行授权来源监测",
  "application.create_draft": "生成投递草稿", "application.update_status": "更新投递状态",
  "notification.preview": "预览通知", "notification.send": "发送通知",
  "interview.prepare": "准备面试材料", "approval.request": "发起审批",
  "audit.read_own_events": "读取我的操作记录",
};
function toolLabel(name) { return TOOL_LABELS[name] || name; }

const LABELS = {
  fact_type: {
    work: "工作经历", project: "项目", responsibility: "职责", achievement: "成果",
    skill_use: "技能应用", certificate: "证书", portfolio: "作品", user_note: "补充说明",
  },
  source_type: {
    resume_parsed: "来自简历解析", user_input: "用户录入",
    growth_deliverable: "成长任务成果", certificate_file: "证书材料",
  },
  evidence_status: {
    material_confirmed: ["材料支持已确认", "green"],
    user_claimed: ["用户自述", "blue"],
    pending_verification: ["待核验", "yellow"],
    rejected: ["已拒绝", "red"],
  },
  milestone_status: { todo: "待开始", doing: "进行中", blocked: "受阻", done: "已完成", archived: "已归档" },
  skill_status: {
    confirmed_with_evidence: ["已确认有材料", "green"], user_claimed: ["用户自述", "blue"],
    pending_verification: ["待核验", "yellow"], learning: ["学习中", "gray"], transferable: ["可迁移", "blue"],
  },
};

/** 把内部 source_ref(如 growth_milestone:uuid)转成人话 */
function humanRef(sourceType, sourceRef) {
  if (!sourceRef) return "";
  if (sourceRef.startsWith("growth_milestone:")) return "来自成长任务";
  if (sourceRef.startsWith("resume:")) return "来自简历";
  return String(sourceRef).slice(0, 40);
}

// ---------- 简历工坊 ----------
// 工坊依赖链:把"我到底卡在哪一步"直接说出来并给按钮。
// 此前页面只显示"暂无事实",用户完全不知道前面还缺简历解析。
function pipelineHtml(p) {
  if (!p) return "";
  // 就绪后这 5 步全是 ✓,对求职者没有信息量:收成一行,只在卡住时展开
  if (p.ready) {
    return `<div class="source-status-note" style="margin-bottom:var(--s4)">依赖链已就绪:`
      + `${(p.steps || []).map((x) => esc(x.label)).join(" → ")}</div>`;
  }
  return `
    <div class="card panel" style="margin-bottom:var(--s4)">
      <div class="panel-head"><h3>还差什么</h3>
        <span class="micro">${p.ready ? "已就绪" : `卡在第 ${(p.steps || []).findIndex((s) => !s.done) + 1} / ${(p.steps || []).length} 步`}</span></div>
      <div class="pipeline">${(p.steps || []).map((s, i) => `
        <div class="pipeline-step ${s.done ? "done" : (i === (p.steps || []).findIndex((x) => !x.done) ? "next" : "todo")}">
          <i>${s.done ? "✓" : i + 1}</i>
          <div class="pipeline-text">
            <strong>${esc(s.label)}</strong>
            <small>${s.done ? `${s.count} 项已完成` : esc(s.hint || "")}</small>
          </div>
          ${!s.done ? `<button class="btn btn-secondary btn-sm" onclick="renderPage('${esc(s.action)}')">${i === (p.steps || []).findIndex((x) => !x.done) ? "去处理" : "前往"}</button>` : ""}
        </div>`).join("")}</div>
      ${p.pending_facts ? `<div class="source-status-note">另有 ${p.pending_facts} 条待核验事实:默认不进入草稿,确认后才可用。</div>` : ""}
    </div>`;
}

window.draftEdit = async function (draftId) {
  const drafts = await api("GET", "/resume/drafts").catch(() => []);
  const d = drafts.find((x) => x.id === draftId);
  if (!d) { toast("草稿不存在,请刷新页面"); return; }
  openModal(`
    <div class="modal-head"><h3>编辑草稿</h3><button class="modal-close" onclick="closeModal()">×</button></div>
    <p class="note">可以直接改正文。保存后事实关联仍按生成时的条目,你手动新增或改写的段落需要你自行确认来源。</p>
    <div class="field"><textarea id="deContent" rows="18" style="min-height:320px">${esc(d.draft_content || "")}</textarea></div>
    <div class="modal-actions"><button class="btn btn-secondary" onclick="closeModal()">取消</button><button class="btn btn-primary" id="deSave">保存</button></div>`);
  document.getElementById("deSave").onclick = async () => {
    try {
      const r = await api("PATCH", `/resume/drafts/${draftId}`, { draft_content: document.getElementById("deContent").value });
      closeModal();
      const bad = ((r.validation && r.validation.issues) || []).length;
      toast(bad ? `已保存;校验发现 ${bad} 处需要核对` : "已保存");
      renderPage("workshop");
    } catch (e) { toast(e.message); }
  };
};

async function renderWorkshop() {
  const body = document.getElementById("pageBody");
  const [facts, drafts, pipeline, master, allJobs] = await Promise.all([
    api("GET", "/resume/facts"),
    api("GET", "/resume/drafts").catch(() => []),
    api("GET", "/resume/pipeline").catch(() => null),
    api("GET", "/resume/master").catch(() => ({ content: "" })),
    api("GET", "/jobs?limit=100").catch(() => []),
  ]);
  const statusTag = (k) => {
    const [text, tone] = LABELS.evidence_status[k] || [k, "gray"];
    return `<span class="tag ${tone}">${esc(text)}</span>`;
  };
  body.innerHTML = `
    <div class="master-layout">
      <section class="card panel">
        <div class="panel-head"><h3>主简历</h3>
          <span class="micro" id="masterState">${master.updated_at ? "已保存 " + fmtTime(master.updated_at) : "尚未保存"}</span></div>
        <p class="note" style="margin-bottom:8px">${esc(master.note || "这是你自己的主简历:直接改,点「保存主简历」。岗位变体都从它派生,不会改到这里。")}</p>
        <textarea id="masterText" class="master-editor" spellcheck="false">${esc(master.content || "")}</textarea>
        <div class="row-actions" style="margin-top:10px">
          <button class="btn btn-primary btn-sm" id="masterSave">保存主简历</button>
          <button class="btn btn-quiet btn-sm" id="masterCopy">复制全文</button>
        </div>
      </section>
      <section class="card panel">
        <div class="panel-head"><h3>岗位变体</h3><span class="micro">从主简历派生 · 可对比差异</span></div>
        <div class="field"><label for="variantJob">目标岗位</label>
          <select id="variantJob">${allJobs.filter((j) => j.status === "active").slice(0, 60)
            .map((j) => `<option value="${j.id}">${esc(j.title)} · ${esc(j.company_name || "")}</option>`).join("")
            || '<option value="">先去「岗位发现」采集岗位</option>'}</select></div>
        <div class="row-actions">
          <button class="btn btn-primary btn-sm" id="variantMake">生成变体并看差异</button>
          <button class="btn btn-secondary btn-sm" id="variantBullets">按条目定制(勾选)</button>
        </div>
        <div id="variantBox" style="margin-top:12px"><p class="note">选一个岗位,点上面的按钮:会用主简历 + 与该岗位对应的已确认事实生成变体,并逐行标出新增/删除。</p></div>
      </section>
    </div>
    <div class="notice-box"><strong>真实性保护:</strong>只有已确认或明确标注为用户自述的事实可进入变体;缺少证据或待核验的内容会被阻止。用户确认不等于第三方独立核验。</div>
    ${pipelineHtml(pipeline)}
    <div class="row-actions" style="margin-bottom:var(--s4)">
      <button class="btn btn-primary btn-sm" id="wfImportFacts">从简历导入事实</button>
      <button class="btn btn-secondary btn-sm" id="wfNewFact">＋ 添加单条事实</button>
      <button class="btn btn-secondary btn-sm" id="wfTailor">✎ 选择事实生成定制草稿</button>
    </div>
    <div class="two-col">
      <div class="card panel">
        <div class="panel-head"><h3>职业事实库</h3><span class="micro">${facts.length} 条</span></div>
        ${facts.slice(0, 8).map((f) => `
          <div class="list-row">
            <div style="min-width:0">
              <div class="job-title-line">
                <strong>${esc(LABELS.fact_type[f.fact_type] || f.fact_type)}</strong>
                ${statusTag(f.evidence_status)}
              </div>
              <div class="company-line">${esc(f.content)}</div>
              <div class="job-meta">
                <span>${esc(LABELS.source_type[f.source_type] || f.source_type)}</span>
                ${humanRef(f.source_type, f.source_ref) ? `<span>${esc(humanRef(f.source_type, f.source_ref))}</span>` : ""}
                <span>${fmtTime(f.created_at)}</span>
              </div>
            </div>
            <div class="row-actions">
              ${f.evidence_status !== "material_confirmed" ? `<button class="btn btn-quiet btn-sm" onclick="factConfirm('${f.id}')">确认</button>` : ""}
              <button class="btn btn-quiet btn-sm" onclick="factDelete('${f.id}')">删除</button>
            </div>
          </div>`).join("") || '<div class="empty-state">暂无事实。可从简历解析结果或成长成果中添加。</div>'}
      </div>
      <div class="card panel">
        <div class="panel-head"><h3>定制草稿</h3><span class="micro">${drafts.length} 份</span></div>
        ${drafts.slice(0, 5).map((d) => `
          <div class="list-row">
            <div style="min-width:0">
              <div class="job-title-line">
                <strong>${esc(d.target_role_name)}</strong>
                <span class="tag ${d.status === "reviewed" ? "green" : "yellow"}">${d.status === "reviewed" ? "已审阅" : "草稿"}</span>
              </div>
              <div class="job-meta">
                <span>陈述 ${d.claims.length} 条</span>
                <span>${d.claims.filter((c) => c.review_status === "approved").length} 已批准</span>
                <span>${fmtTime(d.created_at)}</span>
              </div>
            </div>
            <div class="row-actions">
              <button class="btn btn-secondary btn-sm" onclick="draftDetail('${d.id}')">查看 / 校验</button>
              <button class="btn btn-quiet btn-sm" onclick="draftEdit('${d.id}')">改一改</button>
            </div>
          </div>`).join("") || '<div class="empty-state">暂无草稿。</div>'}
      </div>
    </div>`;
  // ---- 主简历编辑 ----
  const masterText = document.getElementById("masterText");
  document.getElementById("masterSave").onclick = async () => {
    try {
      const r = await api("PUT", "/resume/master", { content: masterText.value, source: "manual" });
      document.getElementById("masterState").textContent = `已保存 ${fmtTime(r.updated_at)}`;
      toast(`主简历已保存(${r.chars} 字符)`);
    } catch (e) { toast(e.message); }
  };
  document.getElementById("masterCopy").onclick = async () => {
    const r = await copyTextSmart(masterText.value, "主简历已复制");
    if (!r.ok && r.method !== "manual") toast("复制失败,已弹出可手动复制的文本框");
  };

  // ---- 岗位变体 ----
  document.getElementById("variantMake").onclick = async (e) => {
    const sel = document.getElementById("variantJob");
    const box = document.getElementById("variantBox");
    if (!sel || !sel.value) { toast("先去「岗位发现」采集岗位"); return; }
    const btn = e.currentTarget;
    btn.disabled = true; btn.textContent = "生成中…";
    try {
      const v = await api("POST", "/resume/variants", { job_id: sel.value });
      const d = v.diff || {};
      box.innerHTML = `
        <div class="analysis-meta">
          <span class="tag green">新增 ${(d.added || []).length} 行</span>
          <span class="tag gray">删除 ${(d.removed || []).length} 行</span>
          <span class="tag gray">保留 ${d.kept || 0} 行</span>
        </div>
        ${(d.added || []).length ? `<div class="jd-body"><h4 class="jd-head">变体新增</h4>
          <ul class="jd-list">${d.added.map((l) => `<li>${esc(l)}</li>`).join("")}</ul></div>` : ""}
        ${(d.removed || []).length ? `<div class="jd-body"><h4 class="jd-head">相对主简历删除</h4>
          <ul class="jd-list">${d.removed.map((l) => `<li>${esc(l)}</li>`).join("")}</ul></div>` : ""}
        <details class="resume-raw" open><summary>变体全文(可编辑)</summary>
          <pre class="variant-text">${esc(v.content)}</pre>
          <div class="row-actions" style="margin-top:8px">
            <button class="btn btn-secondary btn-sm" onclick="draftEdit('${v.variant_id}')">在草稿编辑器里改</button>
          </div>
        </details>
        <p class="note">${esc(v.note || "")}</p>`;
      toast(`已生成「${v.job_title}」变体`);
    } catch (err) { box.innerHTML = `<p class="note text-danger">${esc(err.message)}</p>`; }
    finally { btn.disabled = false; btn.textContent = "生成变体并看差异"; }
  };

  // 按条目定制:主简历里的每条要点可勾选,默认勾选"命中岗位关键词"的条目。
  // 外部验证过的痛点就是逐岗改简历;这里只选不写,避免 AI 编造。
  document.getElementById("variantBullets").onclick = async (e) => {
    const btn = e.currentTarget;
    const box = document.getElementById("variantBox");
    const jobId = (document.getElementById("variantJob") || {}).value;
    if (!jobId) { toast("先选一个目标岗位"); return; }
    const master = (document.getElementById("masterText") || {}).value || "";
    if (!master.trim()) { toast("主简历还是空的"); return; }
    btn.disabled = true; btn.textContent = "分析中…";
    try {
      const kw = await api("GET", `/jobs/${encodeURIComponent(jobId)}/keywords`).catch(() => null);
      const words = ((kw && kw.covered) || []).map((w) => String(w).toLowerCase());
      const lines = master.split("\n");
      const bullets = lines.map((ln, i) => ({ i, ln })).filter((it) => /^\s*[-*]\s+/.test(it.ln));
      const suggest = (ln) => {
        const low = ln.toLowerCase();
        return words.length === 0 || words.some((w) => low.includes(w));
      };
      box.innerHTML = `
        <div class="panel-head" style="margin-bottom:8px"><h3>按条目定制</h3>
          <span class="micro">${kw ? `岗位关键词 ${words.length} 个,已优先勾选命中项` : "该岗位无关键词,全部预勾选"}</span></div>
        ${kw && (kw.missing || []).length ? `<div class="source-status-note">岗位还提到:${(kw.missing || []).map((x) => esc(x)).join("、")} —— 主简历里没有,考虑补一条对应经历。</div>` : ""}
        <div class="bullet-picker">
          ${bullets.map((it) => `<label class="checkline"><input type="checkbox" data-i="${it.i}" ${suggest(it.ln) ? "checked" : ""}/>
            <span>${esc(it.ln.replace(/^\s*[-*]\s+/, ""))}</span></label>`).join("") || '<p class="note">主简历里还没有 "- " 形式的要点。</p>'}
        </div>
        <div class="row-actions" style="margin-top:10px">
          <button class="btn btn-primary btn-sm" id="variantCompose">生成定制版</button>
        </div>
        <div id="variantOut"></div>`;
      document.getElementById("variantCompose").onclick = () => {
        const keep = new Set([...box.querySelectorAll(".bullet-picker input:checked")].map((x) => Number(x.dataset.i)));
        const out = lines.filter((ln, i) => (!/^\s*[-*]\s+/.test(ln)) || keep.has(i)).join("\n");
        const removed = bullets.length - keep.size;
        document.getElementById("variantOut").innerHTML = `
          <div class="source-status-note">已去掉 ${removed} 条未勾选要点,其余内容与主简历一致</div>
          <pre class="variant-text">${esc(out)}</pre>
          <div class="row-actions" style="margin-top:8px">
            <button class="btn btn-secondary btn-sm" id="variantCopy">复制</button>
          </div>`;
        document.getElementById("variantCopy").onclick = async () => {
          const r = await copyTextSmart(out, "定制版已复制");
          if (!r.ok && r.method !== "manual") toast("复制失败,可手动选择上方文本");
        };
      };
    } catch (err) {
      box.innerHTML = `<p class="note text-danger">${esc(err.message)}</p>`;
    } finally {
      btn.disabled = false; btn.textContent = "按条目定制(勾选)";
    }
  };

  document.getElementById("wfImportFacts").onclick = () => importFactsFromResume();
  document.getElementById("wfNewFact").onclick = () => {
    openModal(`
      <div class="modal-head"><h3>添加职业事实</h3><button class="modal-close" onclick="closeModal()">×</button></div>
      <div class="field"><label>事实类型</label><select id="nfType"><option value="work">工作经历</option><option value="project">项目</option><option value="responsibility">职责</option><option value="achievement">成果</option><option value="skill_use">技能应用</option><option value="certificate">证书</option><option value="portfolio">作品</option></select></div>
      <div class="field"><label>内容 *</label><textarea id="nfContent" placeholder="客观描述;不要写没有依据的数字"></textarea></div>
      <div class="field"><label>状态</label><select id="nfStatus"><option value="user_claimed">用户自述(可在草稿中引用,带自述标记)</option><option value="material_confirmed">材料支持已确认</option><option value="pending_verification">待核验(默认禁用)</option></select></div>
      <div class="field"><label>来源说明</label><input type="text" id="nfRef" placeholder="例如:来自简历第2页 / 项目验收记录"/></div>
      <div class="modal-actions"><button class="btn btn-secondary" onclick="closeModal()">取消</button><button class="btn btn-primary" id="nfSave">保存</button></div>`);
    document.getElementById("nfSave").onclick = async () => {
      try {
        await api("POST", "/resume/facts", { fact_type: document.getElementById("nfType").value,
          content: document.getElementById("nfContent").value, evidence_status: document.getElementById("nfStatus").value,
          source_type: "user_input", source_ref: document.getElementById("nfRef").value || null });
        closeModal(); toast("事实已添加"); renderPage("workshop");
      } catch (e) { toast(e.message); }
    };
  };
  document.getElementById("wfTailor").onclick = () => {
    api("GET", "/jobs?limit=100").then((jobs) => {
      openModal(`
        <div class="modal-head"><h3>定制简历草稿</h3><button class="modal-close" onclick="closeModal()">×</button></div>
        <div class="field"><label>目标岗位</label><select id="tdJob">${jobs.map((j) => `<option value="${j.id}">${esc(j.title)} · ${esc(j.company_name || "")}</option>`).join("")}</select></div>
        <div class="field"><label>勾选事实(待核验项不可选)</label>
          <div style="max-height:220px;overflow:auto">
            ${facts.map((f) => {
              const disabled = f.evidence_status === "pending_verification" || f.evidence_status === "rejected";
              return `<label class="checkline" style="align-items:flex-start;padding:6px 0;${disabled ? "opacity:.55;cursor:not-allowed" : ""}">
                <input type="checkbox" class="tdFact" value="${f.id}" ${disabled ? "disabled" : ""}/>
                <span>${esc(f.content)} ${statusTag[f.evidence_status]}</span></label>`;
            }).join("") || '<p class="note">事实库为空</p>'}
          </div></div>
        <p class="note">自述事实会带【自述,待审阅】标记;待核验事实默认禁用(RW-T02)。</p>
        <div class="modal-actions"><button class="btn btn-secondary" onclick="closeModal()">取消</button><button class="btn btn-primary" id="tdGo">生成草稿</button></div>`);
      document.getElementById("tdGo").onclick = async () => {
        try {
          const ids = [...document.querySelectorAll(".tdFact:checked")].map((c) => c.value);
          const d = await api("POST", "/resume/tailor-draft", { job_id: document.getElementById("tdJob").value, fact_ids: ids });
          closeModal();
          openModal(`
            <div class="modal-head"><h3>草稿预览</h3><button class="modal-close" onclick="closeModal()">×</button></div>
            <div class="card panel" style="white-space:pre-wrap;font-size:12px;line-height:1.8">${esc(d.draft_content)}</div>
            <p class="note">${esc(d.note)}</p>
            <div class="modal-actions"><button class="btn btn-secondary" onclick="closeModal()">关闭</button><button class="btn btn-primary" onclick="closeModal();renderPage('workshop')">完成</button></div>`);
        } catch (e) { toast(e.message); }
      };
    });
  };
}
window.factConfirm = function (id) {
  openModal(`
    <div class="modal-head"><h3>确认事实</h3><button class="modal-close" onclick="closeModal()">×</button></div>
    <p class="note">「材料支持并确认」表示有独立材料(文件/证书/记录)支撑且经你确认;只有自述没有材料时请保持自述状态。</p>
    <div class="field"><select id="fcStatus"><option value="material_confirmed">材料支持已确认</option><option value="user_claimed">保持用户自述</option><option value="rejected">拒绝此事实</option></select></div>
    <div class="field"><label>材料来源说明</label><input type="text" id="fcRef" placeholder="例如:证书编号/验收单路径"/></div>
    <div class="modal-actions"><button class="btn btn-secondary" onclick="closeModal()">取消</button><button class="btn btn-primary" id="fcSave">保存</button></div>`);
  document.getElementById("fcSave").onclick = async () => {
    try { await api("POST", `/resume/facts/${id}/confirm`, { evidence_status: document.getElementById("fcStatus").value, source_ref: document.getElementById("fcRef").value || null }); closeModal(); toast("已更新"); renderPage("workshop"); }
    catch (e) { toast(e.message); }
  };
};
window.factDelete = function (id) {
  api("DELETE", `/resume/facts/${id}`).then((r) => {
    toast(r.affected_claims && r.affected_claims.length ? `已删除;${r.affected_claims.length} 条草稿陈述进入待审核(缺失引用)` : "已删除");
    renderPage("workshop");
  }).catch((e) => toast(e.message));
};
// 把草稿的 markdown 渲染成简历视图。
// 此前直接把 `# 简历草稿…/- 条目` 原文塞进滚动框,读起来像源码而不是简历。
function renderDraftHtml(md) {
  const lines = String(md || "").split("\n");
  let title = "";
  let html = "";
  let section = "";
  let bullets = [];
  const notes = [];
  const flush = () => {
    if (!section && !bullets.length) return;
    html += `<div class="resume-section">${section ? `<h3>${esc(section)}</h3>` : ""}`
      + `<div class="resume-timeline">${bullets.map((b) => `<div class="resume-entry"><div class="resume-entry-body">${esc(b)}</div></div>`).join("")}</div></div>`;
    bullets = [];
  };
  for (const raw of lines) {
    const ln = raw.trim();
    if (!ln) continue;
    if (ln.startsWith("# ")) { title = ln.slice(2).trim(); continue; }
    if (ln.startsWith("## ")) { flush(); section = ln.slice(3).trim(); continue; }
    if (ln.startsWith("> ")) { notes.push(ln.slice(2).trim()); continue; }
    if (ln.startsWith("- ")) { bullets.push(ln.slice(2).trim()); continue; }
    bullets.push(ln);
  }
  flush();
  return `
    ${title ? `<div class="draft-head"><h2>${esc(title)}</h2></div>` : ""}
    ${html || '<p class="note">草稿正文为空。</p>'}
    ${notes.length ? `<div class="source-status-note">${notes.map(esc).join(" ")}</div>` : ""}
  `;
}

// 从岗位详情一键准备简历:用已确认/自述的事实生成针对该岗位的草稿,
// 生成后直接打开渲染好的简历视图(可编辑)。
async function prepareResumeForJob(jobId) {
  const facts = await api("GET", "/resume/facts").catch(() => []);
  const usable = (facts || [])
    .filter((f) => ["material_confirmed", "user_claimed"].includes(f.evidence_status))
    .map((f) => f.id);
  if (!usable.length) {
    toast("还没有可用于简历的事实:先去「简历工坊」点「从简历导入事实」");
    closeModal();
    renderPage("workshop");
    return;
  }
  try {
    const d = await api("POST", "/resume/tailor-draft",
      { job_id: jobId, fact_ids: usable.slice(0, 12) });
    toast(`已生成草稿(${(d.claims || []).length} 条陈述),可直接编辑`);
    closeModal();
    await draftDetail(d.draft_id);
  } catch (e) {
    toast(e.message);
  }
}

window.draftDetail = async function (id) {
  const drafts = await api("GET", "/resume/drafts");
  const d = drafts.find((x) => x.id === id);
  if (!d) return;
  const v = await api("POST", "/resume/claims/validate", { draft_id: id }).catch(() => null);
  openModal(`
    <div class="modal-head"><h3>草稿 · ${esc(d.target_role_name)}</h3><button class="modal-close" onclick="closeModal()">×</button></div>
    <div class="card panel resume-card">
      ${renderDraftHtml(d.draft_content)}
      <div class="resume-foot">
        <span>陈述 ${d.claims.length} 条</span>
        <span>${d.claims.filter((c) => c.review_status === "approved").length} 已批准</span>
        <span>${fmtTime(d.created_at)}</span>
        <button class="btn btn-quiet btn-sm" style="margin-left:auto" onclick="draftEdit('${d.id}')">改一改</button>
      </div>
    </div>
    <details class="resume-raw">
      <summary>草稿原文与事实关联</summary>
      <div class="card panel" style="white-space:pre-wrap;font-size:12px;line-height:1.8;margin-top:8px;max-height:240px;overflow:auto">${esc(d.draft_content)}</div>
      ${d.claims.map((cl) => `<div class="list-row"><div class="note">${esc(cl.claim_text)}<br/>事实: ${cl.fact_ids.join(", ") || "无"} · ${cl.source_status} · ${cl.review_status}</div>
      ${cl.review_status === "pending" ? `<button class="btn btn-quiet btn-sm" onclick="claimApprove('${d.id}','${cl.id}')">批准</button>` : ""}</div>`).join("")}
    </details>
    ${v ? `<p class="note">校验结果: <strong>${v.verdict === "pass" ? '<span class="system-ok">通过</span>' : '<span class="system-bad">需人工审核</span>'}</strong> ${v.issues.map((i) => esc(i.issue)).join("; ")}</p>` : ""}
    <div class="modal-actions"><button class="btn btn-secondary" onclick="closeModal()">关闭</button>
    ${d.status !== "reviewed" ? '<button class="btn btn-primary" onclick="draftReview(\'' + d.id + '\')">保存审核结果</button>' : ""}</div>`);
};
window.claimApprove = async function (draftId, claimId) {
  try {
    await api("POST", `/resume/versions/${draftId}/review`, { status: "draft", claim_decisions: { [claimId]: "approved" } });
    toast("陈述已批准"); closeModal(); renderPage("workshop");
  } catch (e) { toast(e.message); }
};
window.draftReview = async function (draftId) {
  try {
    await api("POST", `/resume/versions/${draftId}/review`, { status: "reviewed" });
    toast("已保存审核结果;外发仍需走审批流程"); closeModal(); renderPage("workshop");
  } catch (e) { toast(e.message); }
};

// ---------- 新数据自动刷新 ----------
// 插件在后台同步岗位时,这里轮询计数:变多就提示"新增 N 个岗位"并刷新当前页,
// 用户不用手动 F5 才知道有新岗位进来。
let __jobTotal = null;
async function pollNewJobs() {
  if (document.hidden) return;          // 后台标签页不轮询,省 CPU/电量
  try {
    const st = await api("GET", "/job-stats");
    if (st.total == null) return;
    if (__jobTotal === null) { __jobTotal = st.total; return; }
    if (st.total > __jobTotal) {
      const added = st.total - __jobTotal;
      __jobTotal = st.total;
      toast(`新增 ${added} 个岗位,已刷新`);
      const cur = pageFromPath();
      if (["dashboard", "jobs", "progress"].includes(cur)) renderPage(cur);
    } else if (st.total < __jobTotal) {
      __jobTotal = st.total;
    }
  } catch (e) { /* 未登录或后端重启时静默 */ }
}
setTimeout(pollNewJobs, 8000);
setInterval(pollNewJobs, 40000);

// ---------- 公司招聘板(ATS)同步 ----------
window.syncAts = async function (btn) {
  const provider = (document.getElementById("atsProvider") || {}).value;
  const raw = (document.getElementById("atsTokens") || {}).value || "";
  const tokens = raw.split(/[,，\s]+/).map((x) => x.trim()).filter(Boolean);
  const limit = Number((document.getElementById("atsLimit") || {}).value) || 30;
  const box = document.getElementById("atsResult");
  if (!tokens.length) { toast("先填公司 token,例如 gitlab"); return; }
  btn.disabled = true; btn.textContent = "同步中…";
  box.innerHTML = '<p class="note">正在拉取公开招聘板…</p>';
  try {
    const r = await api("POST", "/sources/ats/sync", { provider, tokens, limit });
    box.innerHTML = `<div class="source-status-note">新增 ${r.imported} 条 · 更新 ${r.updated} 条 · 跳过 ${r.skipped} 条`
      + `${(r.errors || []).length ? ` · 失败:${esc(r.errors.join("; "))}` : ""}</div>
      <div class="micro" style="margin-top:6px">按板:${(r.boards || []).map((b) => `${esc(b.token)} ${b.ok ? b.fetched : "失败"}`).join(" · ")}</div>`;
    if (r.imported) { toast(`已同步 ${r.imported} 条岗位`); pollNewJobs(); }
  } catch (e) {
    box.innerHTML = `<p class="note text-danger">${esc(e.message)}</p>`;
  } finally {
    btn.disabled = false; btn.textContent = "同步";
  }
};
