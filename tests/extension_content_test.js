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
  };
  (spec.kids || []).forEach((k) => el.children.push(build(k, el)));
  // content.js 读的是 el.innerText:这里按"自身文本 + 后代文本"拼出来
  Object.defineProperty(el, "innerText", { get: () => innerText(el), enumerable: true });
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

function makeSandbox(page, url) {
  const root = build(page, null);
  const u = new URL(url);
  const document = {
    title: "AI原生管培 - 某公司 - BOSS直聘",
    body: root,
    querySelector: (s) => queryAll(root, s)[0] || null,
    querySelectorAll: (s) => queryAll(root, s),
  };
  const sandbox = { document, location: { href: u.href, hostname: u.hostname }, console, URL };
  vm.createContext(sandbox);
  // content.js 是一个 IIFE,其完成值就是返回的对象
  const result = vm.runInContext(fs.readFileSync(SRC, "utf8"), sandbox, { filename: SRC });
  return result;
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
  const r = makeSandbox(PAGE, "https://www.zhipin.com/job_detail/abc123.html");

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
  }, "https://www.zhipin.com/web/geek/jobs");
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
  const split = makeSandbox(SPLIT, "https://www.zhipin.com/web/geek/job?query=ai");
  console.log(`       同屏场景: 锁定容器字数=${split.scopeLen} 描述字数=${split.descLen}`);
  check("同屏页面:锁定的是列表面板(复现前提)", (split.scopeLen || 0) > 500, String(split.scopeLen));
  check("同屏页面:描述仍然取到", (split.descLen || 0) > 100, `descLen=${split.descLen}`);
  check("同屏页面:描述进了正文",
    (split.text || "").includes("业务需求洞察与转化"), `text 长度=${(split.text || "").length}`);

  console.log(`\n${passed} passed, ${failures.length} failed`);
  if (failures.length) {
    console.log("失败项:");
    failures.forEach((f) => console.log("  - " + f));
    process.exit(1);
  }
}

main();
