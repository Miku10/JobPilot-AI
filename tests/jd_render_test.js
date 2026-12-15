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

// 技能标签(如「网络运维/Docker」)是短词,保留与否都不影响职责正文;
// 但招聘者卡片这类元信息必须剔除 —— 见下方 RECRUITER 用例。
check("技能标签不会破坏结构", html.includes('class="jd-head"'), html.slice(0, 120));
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

// 用户截图:编号「4、」单独一行,实测渲染成孤零零的编号 + 错位段落
const LONE = [
  "岗位职责",
  "1. 充电桩设备安装、调试与日常维护;",
  "2. 现场故障处理与场站运维保障;",
  "3. 线上远程技术指导与支持;",
  "4、",
  "团队人员管控与工作统筹调配。",
].join("\n");
const lh = renderJdHtml(LONE);
check("只有序号的「4、」与下一行合并成同一项",
  /<li>团队人员管控与工作统筹调配。<\/li>/.test(lh), lh.slice(0, 200));
check("不再出现孤立的编号行",
  !/<li>4、<\/li>/.test(lh) && !/<p class="jd-p">4、<\/p>/.test(lh)
  && (lh.match(/<li>/g) || []).length === 4, String((lh.match(/<li>/g) || []).length));

// 招聘者卡片混进描述开头(用户截图)
const RECRUITER = [
  "周肇星", "刚刚活跃", "中南知了有限公司 · 人事主管",
  "3-5年、本科", "3-5年", "本科", "在线教育", "20-99人",
  "岗位职责",
  "1. 负责公司内部系统的日常维护与故障处理;",
].join("\n");
const rh = renderJdHtml(RECRUITER);
check("开头的招聘者/标签元信息被剔除",
  !rh.includes("周肇星") && !rh.includes("刚刚活跃") && !rh.includes("人事主管") && !rh.includes("20-99人"),
  rh.slice(0, 160));
check("剔除后职责正文仍完整", rh.includes("负责公司内部系统的日常维护与故障处理"), rh.slice(0, 160));

// 用户截图:描述框顶部一大片空白 —— BOSS 正文里夹着 \u200b,
// JS 的 trim() 不认它是空白,于是渲染成一串占高度但看不见的段落。
const ZW = ["\u200b", "\u200b\u200b", "岗位职责", "1. 负责系统的日常维护;", "\u200b"].join("\n");
const zh = renderJdHtml(ZW);
check("零宽字符不产生空段落",
  !/<p class="jd-p">(\s|\u200b)*<\/p>/.test(zh) && !zh.includes("\u200b"), JSON.stringify(zh.slice(0, 120)));
check("零宽字符清掉后标题仍是标题", /class="jd-head">岗位职责</.test(zh), zh.slice(0, 120));

console.log(`\n${passed} passed, ${failures.length} failed`);
if (failures.length) {
  failures.forEach((f) => console.log("  - " + f));
  process.exit(1);
}
