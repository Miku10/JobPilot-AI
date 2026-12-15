// 岗位描述排版测试:从 app.js 抽出真实的 renderJdHtml 执行,不重写逻辑。
//
// 覆盖:BOSS 抓来的真实文本形态 ——
//   顶部一排技能标签 → 【岗位职责】→ 1、/①② 编号项 → - 子项 → 纯文本段落
//
// 运行:node tests/jd_render_test.js
"use strict";

const fs = require("fs");
const path = require("path");
const vm = require("vm");

const APP = path.join(__dirname, "..", "web", "static", "app.js");
const src = fs.readFileSync(APP, "utf8");

const start = src.indexOf("// ---------- 岗位描述排版");
const end = src.indexOf("function jobCardHtml(");
if (start < 0 || end < 0 || end <= start) {
  console.error("找不到 renderJdHtml 区块,APPJS 结构变了?");
  process.exit(1);
}
const block = src.slice(start, end);

const sandbox = {
  esc: (s) => String(s == null ? "" : s)
    .replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])),
};
vm.createContext(sandbox);
vm.runInContext(block + "\n;globalThis.__r = renderJdHtml;", sandbox);
const renderJdHtml = sandbox.__r;

let passed = 0;
const failures = [];
function check(name, cond, extra) {
  if (cond) { passed += 1; console.log(`  PASS  ${name}`); }
  else { failures.push(name + (extra ? ` — ${extra}` : "")); console.log(`  FAIL  ${name}` + (extra ? ` — ${extra}` : "")); }
}

const SAMPLE = [
  "网络运维", "Docker", "Kubernetes", "系统运维", "计算机相关专业",
  "岗位职责",
  "1.负责用友U9 ERP、OA、企业邮箱等核心系统的日常运维；",
  "2.负责账号与权限配置、账套维护、基础主数据维护；",
  "- 参与值班与故障响应",
  "- 输出运维文档",
  "任职要求",
  "①本科及以上学历，计算机相关专业；",
  "②3年以上相关经验；",
  "我们希望你沟通能力强，能跨团队协作。",
].join("\n");

const html = renderJdHtml(SAMPLE);

check("顶部技能标签渲染成 tag", /class="jd-tags"/.test(html) && html.includes("网络运维") && html.includes("Kubernetes"));
check("【岗位职责】渲染成小标题", /class="jd-head">岗位职责</.test(html));
check("与任职要求都成为小标题", /class="jd-head">任职要求</.test(html));
check("数字编号渲染成有序列表", /<ol class="jd-list"><li>负责用友U9/.test(html));
check("中文圈号也进有序列表", /<ol[^>]*>(?:(?!<\/ol>).)*本科及以上学历/s.test(html));
check("短横线子项渲染成无序列表", /<ul class="jd-list"><li>参与值班与故障响应<\/li>/.test(html));
check("正文句子渲染成段落", /<p class="jd-p">我们希望你沟通能力强/.test(html));
check("原始文本没有被逐行原样塞进去",
  !html.includes("1.负责用友U9") && !html.includes("- 参与值班与故障响应"),
  html.slice(0, 160));
check("HTML 特殊字符被转义", (() => {
  const h = renderJdHtml("1.负责 <script> 注入测试");
  return h.includes("&lt;script&gt;") && !h.includes("<script>");
})());
check("空描述给出提示", renderJdHtml("").includes("没有抓到岗位描述正文"));
check("单行正文不会误判成标签", (() => {
  const h = renderJdHtml("负责公司内部系统的日常维护与故障处理。");
  return h.includes('class="jd-p"') && !h.includes("jd-tags");
})());

// 公共服务来源:多个字段挤在一行用 | 分隔
const PIPE = "职业分类:审计专业人员|招聘条件:协助项目经理开拓业务,做好客户关系|"
  + "招聘人数:18人|联系人:杨先生|工作地址:陕西省宝鸡市凤翔区|更新日期:2026-12-11";
const ph = renderJdHtml(PIPE);
check("竖线分隔的字段被拆成键值行", /class="jd-kvs"/.test(ph) && /<b>招聘人数<\/b><span>18人<\/span>/.test(ph));
check("竖线文本不再整段挤成一坨", !ph.includes("|") && !ph.includes('class="jd-p"'));

console.log(`\n${passed} passed, ${failures.length} failed`);
if (failures.length) {
  failures.forEach((f) => console.log("  - " + f));
  process.exit(1);
}
