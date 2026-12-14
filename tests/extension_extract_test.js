// 插件岗位提取回归测试:在沙箱里真实加载 background.js,验证详情接口能被提取。
//
// 钉住两个实测缺陷:
// 1) extractJobs 只收集"对象数组",而 BOSS 的 job/detail.json 返回的是
//    单个对象(zpData.jobInfo.postDescription) → 岗位描述从来没被提取过;
// 2) 描述带 HTML 标签,入库前应清掉。
//
// 运行:node tests/extension_extract_test.js
"use strict";

const fs = require("fs");
const path = require("path");
const vm = require("vm");

const SRC = path.join(__dirname, "..", "web", "extension", "background.js");

function makeSandbox() {
  const noop = () => {};
  const store = {
    sync: { get: async () => ({}), set: async () => {} },
    local: { get: async () => ({}), set: async () => {}, remove: async () => {} },
    session: { get: async () => ({}), set: async () => {}, remove: async () => {} },
  };
  const sandbox = {
    console,
    setTimeout: (fn) => (typeof fn === "function" ? undefined : 0),
    clearTimeout: noop,
    // 关键:测试里的 setInterval 必须是空实现,否则进程不会退出
    setInterval: () => 0,
    clearInterval: noop,
    URL,
    JSON,
    Object,
    Array,
    String,
    Number,
    Set,
    Map,
    Promise,
    fetch: async () => ({ ok: true, status: 200, json: async () => ({}) }),
    chrome: {
      runtime: {
        onMessage: { addListener: noop },
        sendMessage: noop,
        lastError: null,
        getURL: (p) => `chrome-extension://test/${p}`,
      },
      storage: store,
      tabs: { onUpdated: { addListener: noop }, reload: async () => ({}) },
      scripting: { executeScript: async () => [] },
      alarms: { create: noop, onAlarm: { addListener: noop } },
      permissions: { request: async () => true },
    },
  };
  sandbox.globalThis = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(SRC, "utf8"), sandbox, { filename: SRC });
  return sandbox;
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

const LIST_PAYLOAD = {
  code: 0,
  message: "成功",
  zpData: {
    jobList: [
      {
        encryptJobId: "job-abc",
        jobName: "技术支持工程师",
        salaryDesc: "11-20K",
        brandName: "EMQ",
        cityName: "广州市",
        areaDistrict: "天河区",
        jobLabels: ["1-3年", "本科"],
        brandIndustry: "计算机软件",
        securityId: "sek-should-not-be-sent",
        bossName: "王先生",
      },
      {
        encryptJobId: "job-def",
        jobName: "后端开发工程师",
        salaryDesc: "15-25K·13薪",
        brandName: "某数里行间",
        cityName: "长沙市",
      },
    ],
  },
};

// BOSS 详情接口:单个对象,不是数组。这是此前完全提取不到的形态。
const DETAIL_PAYLOAD = {
  code: 0,
  zpData: {
    jobInfo: {
      encryptJobId: "job-abc",
      jobName: "技术支持工程师",
      brandName: "EMQ",
      salaryDesc: "11-20K",
      cityName: "广州市",
      postDescription:
        "<p>岗位职责：</p><p>1、负责企业级消息中间件的售前与售后技术支持；</p>"
        + "<p>2、主导客户现场部署与故障排查，输出技术方案。</p><br/>任职要求：<p>熟悉 Linux、Docker</p>",
    },
  },
};

function main() {
  const sb = makeSandbox();

  check("background.js 已加载", typeof sb.extractJobs === "function");

  const list = sb.extractJobs(LIST_PAYLOAD);
  check("列表接口提取到 2 条", list.length === 2, `实际 ${list.length}`);
  if (list.length === 2) {
    check("列表字段完整", list[0].title === "技术支持工程师" && list[0].salary === "11-20K"
      && list[0].company === "EMQ" && list[0].city === "广州市", JSON.stringify(list[0]));
    check("招聘者姓名不上报", list[0].bossName === undefined, JSON.stringify(list[0]));
    check("securityId 不上报", list[0].securityId === undefined && list[0].security_id === undefined);
    check("标签被保留", !!list[0].labels, String(list[0].labels));
  }

  const detail = sb.extractJobs(DETAIL_PAYLOAD);
  check("详情接口(单个对象)也能提取", detail.length === 1, `实际 ${detail.length}`);
  if (detail.length === 1) {
    const d = detail[0];
    check("岗位描述被提取出来", !!d.desc && d.desc.includes("售前与售后技术支持"),
      JSON.stringify(String(d.desc).slice(0, 80)));
    check("描述里的 HTML 标签已清除", !/<[a-z]/i.test(d.desc || ""), JSON.stringify(String(d.desc).slice(0, 80)));
    check("描述保留了换行结构", (d.desc || "").includes("\n"), JSON.stringify(String(d.desc).slice(0, 60)));
    check("详情记录带 job_id", d.job_id === "job-abc", String(d.job_id));
  }

  // 只有标题、没有薪资/公司/描述的碎片不应入库
  const junk = sb.extractJobs({ zpData: { foo: [{ jobName: "只有标题" }] } });
  check("只有标题的碎片被丢弃", junk.length === 0, JSON.stringify(junk));

  // 同一个响应里同一岗位出现两次(列表 + 详情)只应留一条
  const dup = sb.extractJobs({ a: LIST_PAYLOAD.zpData.jobList, b: [LIST_PAYLOAD.zpData.jobList[0]] });
  check("同一岗位重复出现只留一条", dup.length === 2, `实际 ${dup.length}`);

  console.log(`\n${passed} passed, ${failures.length} failed`);
  if (failures.length) {
    console.log("失败项:");
    failures.forEach((f) => console.log("  - " + f));
    process.exit(1);
  }
}

main();
