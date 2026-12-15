// harvest.js 回归测试:验证"点卡片读详情面板"这条路径。
//
// 钉住上一版的两个真实错误:
//   1) 点了卡片里的 <a href="/job_detail/…"> → 变成链接跳转,详情面板根本没切换;
//   2) 读描述要求文本以"职位描述"开头 → 实际容器里是"职位福利/头衔"打头,被判成 0 字。
//
// 运行:node tests/extension_harvest_test.js
"use strict";

const fs = require("fs");
const path = require("path");
const vm = require("vm");

const SRC = path.join(__dirname, "..", "web", "extension", "harvest.js");

function build(spec, parent) {
  const el = {
    tag: spec.tag || "div",
    cls: String(spec.cls || "").split(/\s+/).filter(Boolean),
    attrs: spec.attrs || {},
    children: [],
    parent,
    _own: spec.text || "",
    _ls: {},
  };
  (spec.kids || []).forEach((k) => el.children.push(build(k, el)));
  Object.defineProperty(el, "innerText", { get: () => innerText(el), enumerable: true });
  Object.defineProperty(el, "textContent", { get: () => innerText(el), enumerable: true });
  el.href = spec.href || "";
  el.querySelector = (s) => queryAll(el, s)[0] || null;
  el.querySelectorAll = (s) => queryAll(el, s);
  el.scrollIntoView = () => {};
  el.click = () => { clicks.push({ from: "click()", cls: el.cls.join(" "), tag: el.tag }); };
  el.dispatchEvent = (ev) => { clicks.push({ from: "dispatch", type: ev && ev.type, cls: el.cls.join(" ") }); return true; };
  el.addEventListener = () => {};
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

let clicks = [];

function matchToken(el, tok) {
  // 复合选择器: tag.class / tag[attr] / a[href*="…"] 由若干段组成,全部要满足
  const parts = [];
  const re = /[a-zA-Z][\w-]*|\.[-\w]+|#[-\w]+|\[[^\]]+\]/g;
  let m;
  while ((m = re.exec(tok))) parts.push(m[0]);
  if (!parts.length) return false;
  const hasTag = /^[a-zA-Z]/.test(parts[0]);
  if (hasTag && el.tag !== parts[0].toLowerCase()) return false;
  for (const p of parts.slice(hasTag ? 1 : 0)) {
    if (p.startsWith(".")) { if (!el.cls.includes(p.slice(1))) return false; continue; }
    if (p.startsWith("#")) { if (el.id !== p.slice(1)) return false; continue; }
    const attr = p.match(/^\[([a-zA-Z-]+)([*^$]?=['"]?([^'"\]]*)['"]?)?\]$/);
    if (!attr) return false;
    const val = el.attrs && el.attrs[attr[1]];
    if (val == null) return false;
    if (attr[2] && attr[2].startsWith("*=") && !String(val).includes(attr[3] || "")) return false;
    if (attr[2] && attr[2].startsWith("^=") && !String(val).startsWith(attr[3] || "")) return false;
    if (attr[2] && attr[2].startsWith("=") && String(val) !== (attr[3] || "")) return false;
  }
  return true;
}

function matches(el, sel) {
  const chain = sel.trim().split(/\s+/);
  if (!matchToken(el, chain[chain.length - 1])) return false;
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
      if (matches(el, one.trim())) { out.push(el); break; }
    }
    el.children.forEach(walk);
  })(root);
  return out;
}

// 详情面板文本**不以"职位描述"开头** —— 这是上一版判 0 字的真实形态
const PANEL_TEXT = ["福利：五险一金", "岗位：AI客户成功", "1、深入洞察客户业务场景与痛点，联动销售团队完成方案讲解。",
  "2、负责产品接入、调试与交付，跟进上线效果。"].join("\n");

const PAGE = {
  tag: "div",
  kids: [
    {
      tag: "ul", cls: "job-list-box",
      kids: Array.from({ length: 3 }, (_, i) => ({
        tag: "li", cls: "job-card-box",
        kids: [
          {
            tag: "a", cls: "job-card-left",
            href: `https://www.zhipin.com/job_detail/enc${i}abc.html`,
            attrs: { href: `/job_detail/enc${i}abc.html` },
            kids: [
              { tag: "span", cls: "job-name", text: `岗位${i}` },
              { tag: "span", cls: "job-salary", text: "12-20K·16薪" },
            ],
          },
          { tag: "div", cls: "company-name", text: `公司${i}` },
        ],
      })),
    },
    { tag: "div", cls: "job-detail-box", text: PANEL_TEXT },
    { tag: "div", cls: "job-area", text: "广州 天河区" },
  ],
};

async function run(page, opts) {
  clicks = [];
  const root = build(page, null);
  const document = {
    querySelector: (s) => queryAll(root, s)[0] || null,
    querySelectorAll: (s) => queryAll(root, s),
  };
  const sandbox = {
    document, console, setTimeout: (fn, ms) => setTimeout(fn, 0), Promise, Object, Array, String, Number,
  };
  sandbox.globalThis = sandbox;
  sandbox.__jpOpts = opts || {};
  vm.createContext(sandbox);
  const out = vm.runInContext(fs.readFileSync(SRC, "utf8"), sandbox, { filename: SRC });
  return { r: await out, clicks };
}

let passed = 0;
const failures = [];
function check(name, cond, extra) {
  if (cond) { passed += 1; console.log(`  PASS  ${name}`); }
  else { failures.push(name + (extra ? ` — ${extra}` : "")); console.log(`  FAIL  ${name}` + (extra ? ` — ${extra}` : "")); }
}

(async () => {
  const { r, clicks } = await run(PAGE, { index: 1 });

  check("harvest 正常返回", r && r.ok === true, JSON.stringify(r && Object.keys(r)));
  check("卡片总数正确", r.total === 3, String(r.total));
  check("点的是卡片本身,不是里面的链接",
    clicks.some((c) => c.cls.includes("job-card-box")), JSON.stringify(clicks));
  check("没有对 <a> 触发点击(避免链接跳转)",
    !clicks.some((c) => c.cls.includes("job-card-left")), JSON.stringify(clicks));
  check("取到详情面板描述(不以'职位描述'开头也要取到)",
    !!r.jd && r.jd.includes("深入洞察客户业务场景"), JSON.stringify(String(r.jd).slice(0, 40)));
  check("jdLen 与实际一致", r.jdLen === (r.jd || "").length, `${r.jdLen} vs ${(r.jd || "").length}`);
  check("从链接取到 job_id", r.job_id === "enc1abc", String(r.job_id));
  check("取到岗位标题与公司", r.title === "岗位1" && r.company === "公司1", JSON.stringify({ t: r.title, c: r.company }));
  check("取到城市", !!r.city, String(r.city));

  const done = await run(PAGE, { index: 9 });
  check("超出范围返回 done", done.r.done === true && done.r.jd === "", JSON.stringify(done.r));

  const empty = await run({ tag: "div", kids: [{ tag: "p", text: "无卡片" }] }, { index: 0 });
  check("没有卡片时给出原因", empty.r.ok === false && empty.r.total === 0, JSON.stringify(empty.r));

  // 真实 BOSS 页面的噪声行(用户截图):按钮/推广文案被当成岗位职责抓进去
  const NOISY = {
    tag: "div",
    kids: [
      { tag: "ul", cls: "job-list-box", kids: [{ tag: "li", cls: "job-card-box", kids: [
        { tag: "span", cls: "job-name", text: "运维工程师" },
        { tag: "div", text: "长沙·岳麓区" },
      ] }] },
      { tag: "div", cls: "job-detail-box", text: [
        "职位描述",
        "工作职责：",
        "1、负责客户现场部署与故障排查。",
        "去App",
        "与BOSS随时沟通",
        "2、输出方案文档与复盘记录。",
        "前往App",
        "举报",
      ].join("\n") },
    ],
  };
  const noisy = await run(NOISY, { index: 0 });
  const jd = String(noisy.r.jd || "");
  check("噪声行被剔除(去App/前往App/与BOSS随时沟通)",
    !/去App|前往App|与BOSS随时沟通|举报/.test(jd), JSON.stringify(jd.slice(0, 120)));
  check("噪声剔除后正文仍完整",
    jd.includes("负责客户现场部署") && jd.includes("输出方案文档与复盘"), JSON.stringify(jd.slice(0, 120)));
  check("不再把「职位描述」标题写进正文", !jd.startsWith("职位描述"), JSON.stringify(jd.slice(0, 20)));

  console.log(`\n${passed} passed, ${failures.length} failed`);
  if (failures.length) {
    failures.forEach((f) => console.log("  - " + f));
    process.exit(1);
  }
})();
