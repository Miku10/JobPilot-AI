// content.js 职位描述提取回归测试。
//
// 在沙箱里**真实加载** content.js,喂一个模拟 BOSS「左侧列表 + 右侧详情」同屏的 DOM。
// 钉住实测缺陷:上一版把描述搜索范围限定在"文字量最大的容器",而 BOSS 上那个
// 容器经常是左侧列表面板 → 描述永远取不到(用户:重新装插件后仍然采不到职位描述)。
//
// 运行:node tests/extension_content_test.js
"use strict";

const fs = require("fs");
const path = require("path");
const vm = require("vm");

const SRC = path.join(__dirname, "..", "web", "extension", "content.js");

const DUTY_TEXT = [
  "职位描述",
  "",
  "岗位职责描述",
  "1. 业务需求洞察与转化：深入业务一线，与业务团队紧密协同，梳理业务全流程。",
  "2. AI应用落地与部署：参与通用AI模型/工具的定制化适配、集成与部署工作。",
  "3. 项目闭环与迭代优化：持续跟踪AI方案的上线应用效果，收集业务端用户反馈。",
  "4. 前沿技术探索与创新：持续跟踪大模型、Agent、RPA等AI领域前沿技术。",
].join("\n");

// 列表面板故意做得比详情面板更长,复现"最大容器 = 左列表"的真实情况
const listCards = Array.from({ length: 12 }, (_, i) => ({
  tag: "li",
  cls: "job-card-box",
  kids: [
    { tag: "span", cls: "job-name", text: `列表岗位${i}号开发工程师` },
    { tag: "span", cls: "job-salary", text: "10-20K" },
    { tag: "span", cls: "company-name", text: `列表公司${i}号科技有限公司` },
    { tag: "div", cls: "job-card-footer", text: "经验1-3年 本科 五险一金 年终奖 带薪年假 定期体检" },
  ],
}));

const PAGE = {
  tag: "div",
  kids: [
    {
      tag: "div", cls: "job-banner",
      kids: [
        { tag: "span", cls: "name", text: "AI原生管培" },
        { tag: "span", cls: "salary", text: "11-20K" },
        { tag: "span", cls: "location", text: "广州·天河区" },
      ],
    },
    { tag: "div", cls: "job-list-box", kids: listCards },
    {
      tag: "div", cls: "job-detail-box",
      kids: [
        { tag: "h3", text: "职位描述" },
        { tag: "div", cls: "job-sec-text", text: DUTY_TEXT },
        {
          tag: "div", cls: "company-info",
          kids: [{ tag: "a", text: "EMQ" }, { tag: "span", text: "公司信息 不需要融资 100-499人" }],
        },
      ],
    },
  ],
};

// ---- 极简 DOM:够 content.js 用即可(tag / .class / #id / 后代选择器 / 逗号分组) ----
function build(spec, parent) {
  const el = {
    tag: spec.tag || "div",
    cls: String(spec.cls || "").split(/\s+/).filter(Boolean),
    id: spec.id || "",
    children: [],
    parent,
    _own: spec.text || "",
    _ls: {},
  };
  (spec.kids || []).forEach((k) => el.children.push(build(k, el)));
  // content.js 读的是 el.innerText:这里按"自身文本 + 后代文本"拼出来
  Object.defineProperty(el, "innerText", { get: () => innerText(el), enumerable: true });
  // open 分支会在卡片内部找可点击元素
  el.querySelector = (s) => queryAll(el, s)[0] || null;
  el.querySelectorAll = (s) => queryAll(el, s);
  return el;
}

function innerText(el) {
  const parts = [];
  if (el._own) parts.push(el._own);
  for (const c of el.children) {
    const t = innerText(c);
    if (t) parts.push(t);
  }
  return parts.join("\n");
}

function matchToken(el, tok) {
  if (tok.startsWith(".")) return el.cls.includes(tok.slice(1));
  if (tok.startsWith("#")) return el.id === tok.slice(1);
  return el.tag === tok;
}

function matches(el, sel) {
  const chain = sel.trim().split(/\s+/);
  if (!chain.length || !matchToken(el, chain[chain.length - 1])) return false;
  let i = chain.length - 2;
  let cur = el.parent;
  while (i >= 0) {
    let hit = false;
    while (cur) {
      if (matchToken(cur, chain[i])) { hit = true; cur = cur.parent; break; }
      cur = cur.parent;
    }
    if (!hit) return false;
    i--;
  }
  return true;
}

function queryAll(root, sel) {
  const out = [];
  (function walk(el) {
    for (const one of sel.split(",")) {
      if (matches(el, one)) { out.push(el); break; }
    }
    el.children.forEach(walk);
  })(root);
  return out;
}

function makeSandbox(page, url, opts) {
  const root = build(page, null);
  const u = new URL(url);
  const clicked = [];
  const events = [];
  (function mark(el) {
    el.click = () => clicked.push({ el, kind: "click()" });
    el.scrollIntoView = () => {};
    el.getBoundingClientRect = () => ({ left: 10, top: 20, width: 200, height: 80, right: 210, bottom: 100 });
    el.addEventListener = (type, fn) => { (el._ls[type] = el._ls[type] || []).push(fn); };
    el.dispatchEvent = (ev) => {
      events.push({ tag: el.tag, cls: el.cls.join(" "), type: ev && ev.type });
      return true;
    };
    el.children.forEach(mark);
  })(root);
  const document = {
    title: "AI原生管培 - 某公司 - BOSS直聘",
    body: root,
    querySelector: (s) => queryAll(root, s)[0] || null,
    querySelectorAll: (s) => queryAll(root, s),
  };
  class FakeEvent {
    constructor(type, init) { this.type = type; Object.assign(this, init || {}); }
  }
  const sandbox = {
    document, location: { href: u.href, hostname: u.hostname }, console, URL,
    PointerEvent: FakeEvent, MouseEvent: FakeEvent,
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  sandbox.__jpOpts = opts || {};
  vm.createContext(sandbox);
  const result = vm.runInContext(fs.readFileSync(SRC, "utf8"), sandbox, { filename: SRC });
  return { result, clicked, events };
}

let passed = 0;
const failures = [];

function check(name, cond, extra) {
  if (cond) {
    passed += 1;
    console.log(`  PASS  ${name}`);
  } else {
    failures.push(name + (extra ? ` — ${extra}` : ""));
    console.log(`  FAIL  ${name}` + (extra ? ` — ${extra}` : ""));
  }
}

function main() {
  const r = makeSandbox(PAGE, "https://www.zhipin.com/job_detail/abc123.html").result;

  check("content.js 正常返回结果", r && r.ok === true, JSON.stringify(r && Object.keys(r)));
  console.log(`       锁定容器=${r.scoped ? "是" : "否"} 容器字数=${r.scopeLen} 描述字数=${r.descLen}`);

  check("职位描述被取到", (r.descLen || 0) > 100, `descLen=${r.descLen}`);
  const desc = (r.fields || {}).description_text || "";
  check("描述含岗位职责正文", desc.includes("业务需求洞察与转化"), desc.slice(0, 80));
  check("描述保留了编号条目", (desc.match(/\d+\./g) || []).length >= 3, String((desc.match(/\d+\./g) || []).length));
  check("描述没混进'公司信息'尾巴", !desc.includes("不需要融资"), desc.slice(-80));

  check("正文里也能找到描述(容器选错时也能兜住)",
    (r.text || "").includes("业务需求洞察与转化"), `text 长度=${(r.text || "").length}`);
  check("标题取到", (r.fields || {}).title === "AI原生管培", (r.fields || {}).title);
  check("薪资取到", (r.fields || {}).salary_text === "11-20K", (r.fields || {}).salary_text);

  // 没有任何描述区块的页面:不该硬编出内容
  const bare = makeSandbox({
    tag: "div",
    kids: [{ tag: "div", cls: "job-list-box", kids: listCards }],
  }, "https://www.zhipin.com/web/geek/jobs").result;
  check("无描述页面返回 0 字而不是乱抓", (bare.descLen || 0) === 0, String(bare.descLen));

  // 复现用户实际遇到的形态:"左列表 + 右详情"同屏,
  // 而列表面板文字量更大 → 上一版把 detail 锁定成列表面板,描述在它里面永远找不到。
  const SPLIT = {
    tag: "div",
    kids: [
      { tag: "div", cls: "job-banner", kids: [
        { tag: "span", cls: "name", text: "FDE 交付工程师" },
        { tag: "span", cls: "salary", text: "20-35K" },
      ] },
      { tag: "div", cls: "job-list-box job-detail", kids: listCards },   // 文字量最大的容器 = 列表
      { tag: "div", cls: "right-detail", kids: [
        { tag: "div", cls: "job-sec-text", text: DUTY_TEXT },
      ] },
    ],
  };
  const split = makeSandbox(SPLIT, "https://www.zhipin.com/web/geek/job?query=ai").result;
  console.log(`       同屏场景: 锁定容器字数=${split.scopeLen} 描述字数=${split.descLen}`);
  check("同屏页面:锁定的是列表面板(复现前提)", (split.scopeLen || 0) > 500, String(split.scopeLen));
  check("同屏页面:描述仍然取到", (split.descLen || 0) > 100, `descLen=${split.descLen}`);
  check("同屏页面:描述进了正文",
    (split.text || "").includes("业务需求洞察与转化"), `text 长度=${(split.text || "").length}`);

  // 点开卡片:BOSS 列表接口不含职位描述,插件需要逐张点开让页面自己请求详情
  const opened = makeSandbox(SPLIT, "https://www.zhipin.com/web/geek/job?query=ai",
                             { action: "open", index: 2 });
  check("点开第 3 张卡片", opened.result && opened.result.opened === true, JSON.stringify(opened.result));
  check("返回卡片总数", opened.result && opened.result.total === 12, String(opened.result && opened.result.total));
  const types = opened.events.map((e) => e.type);
  check("派发完整鼠标事件序列(而非只调 click)",
    ["pointerdown", "mousedown", "mouseup", "click"].every((t) => types.includes(t)), types.join(","));
  check("带回了卡片标题用于对号", !!(opened.result && opened.result.title),
    JSON.stringify(opened.result && { t: opened.result.title, c: opened.result.company }));

  const chk = makeSandbox(SPLIT, "https://www.zhipin.com/web/geek/job?query=ai",
                         { action: "check" }).result;
  check("check 动作返回当前详情标题", !!(chk && chk.detailTitle), JSON.stringify(chk));
  check("check 动作报告描述字数", chk && typeof chk.detailDescLen === "number", JSON.stringify(chk));

  // 真实 BOSS 形态(用户截图):详情容器 633 字,但开头是菜单文字,
  // "职位描述"锚点在中间。上一版要求文本以标题开头 → 被判成 0 字。
  const NOISY = {
    tag: "div",
    kids: [
      { tag: "div", cls: "job-banner", kids: [
        { tag: "span", cls: "name", text: "IT运维工程师" },
        { tag: "span", cls: "salary", text: "8-11K" },
      ] },
      { tag: "div", cls: "job-detail-box", kids: [
        { tag: "div", text: "想要什么工作\n添加后将推荐出准确职位\n添加求职意向\nIT运维工程师\n元\n长沙\n3-5年\n本科\n收藏\n立即沟通\n举报\n微信扫码分享" },
        { tag: "div", cls: "job-sec-text", text: "职位描述\n负责桌面运维、服务器巡检与故障处置,保障办公系统稳定运行。\n去App\n与BOSS随时沟通\n前往App" },
      ] },
    ],
  };
  const noisy = makeSandbox(NOISY, "https://www.zhipin.com/job_detail/noisy.html").result;
  console.log(`       噪声详情区: 容器字数=${noisy.scopeLen} 描述字数=${noisy.descLen}`);
  check("详情区开头是菜单文字时仍能取到描述(不再判 0 字)",
    (noisy.descLen || 0) > 20, `descLen=${noisy.descLen}`);
  check("描述从「职位描述」锚点起,不含菜单噪声",
    !(noisy.fields.description_text || "").includes("添加求职意向")
      && (noisy.fields.description_text || "").includes("桌面运维"),
    String(noisy.fields.description_text).slice(0, 60));
  check("不含按钮/推广行(去App / 与BOSS随时沟通 / 前往App)",
    !/去App|前往App|与BOSS随时沟通/.test(noisy.fields.description_text || ""),
    String(noisy.fields.description_text).slice(0, 120));

  const beyond = makeSandbox(SPLIT, "https://www.zhipin.com/web/geek/job?query=ai",
                             { action: "open", index: 99 }).result;
  check("超出范围不点击", beyond && beyond.opened === false, JSON.stringify(beyond));

  const none = makeSandbox({ tag: "div", kids: [{ tag: "p", text: "空页面" }] },
                           "https://www.zhipin.com/web/geek/jobs", { action: "open", index: 0 }).result;
  check("没有卡片时明确返回原因", none && none.opened === false && none.total === 0, JSON.stringify(none));

  console.log(`\n${passed} passed, ${failures.length} failed`);
  if (failures.length) {
    console.log("失败项:");
    failures.forEach((f) => console.log("  - " + f));
    process.exit(1);
  }
}

main();
