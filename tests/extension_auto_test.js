// 自动旁听 + 四字段闸门 回归测试。
//
// 用户要求:
//   1) 只监听对应岗位网页(zhipin/zhaopin/yupao),其他网站一律不接管;
//   2) 打开岗位页自动旁听并自动推送,不需要手动开始/结束;
//   3) 职位名称 / 职位描述 / 薪资 / 工作地点 缺一不可 —— 缺的不能入库。
//
// 做法:在沙箱里真实加载 background.js,捕获它注册的 onMessage 监听器,
// 用真实消息序列(arm → jp_evt → disarm)驱动,断言最终 POST 出去的 body。
//
// 运行:node tests/extension_auto_test.js
"use strict";

const fs = require("fs");
const path = require("path");
const vm = require("vm");

const SRC = path.join(__dirname, "..", "web", "extension", "background.js");

function makeSandbox(tabs) {
  const noop = () => {};
  const listeners = [];
  const mem = {};
  const posts = [];
  const store = {
    // flush 需要采集令牌,否则在建闸门前就返回了(测试桩必须给)
    sync: { get: async () => ({ endpoint: "http://127.0.0.1:8000", token: "test-token-123456" }) },
    local: {
      get: async (k) => (typeof k === "string" ? { [k]: mem[k] } : { ...mem }),
      set: async (o) => { Object.assign(mem, o); },
      remove: async (k) => { delete mem[k]; },
    },
    session: {
      get: async (k) => (typeof k === "string" ? { [k]: mem[k] } : { ...mem }),
      set: async (o) => { Object.assign(mem, o); },
      remove: async (k) => { delete mem[k]; },
    },
  };
  const sandbox = {
    console, URL, JSON, Object, Array, String, Number, Set, Map, Promise, Math, Date,
    setTimeout: () => 0, clearTimeout: noop, clearInterval: noop, setInterval: () => 0,
    fetch: async (url, opts) => {
      posts.push({ url: String(url), body: JSON.parse(opts.body) });
      return { ok: true, status: 200, json: async () => ({ ok: true, imported: 1 }) };
    },
    chrome: {
      runtime: {
        onMessage: { addListener: (fn) => listeners.push(fn) },
        sendMessage: noop,
        lastError: null,
        getURL: (p) => `chrome-extension://t/${p}`,
      },
      storage: store,
      tabs: {
        onUpdated: { addListener: noop },
        onRemoved: { addListener: noop },
        onActivated: { addListener: noop },
        // 自动旁听靠它判断"有没有岗位页开着"
        query: async () => tabs,
        reload: async () => ({}),
      },
      // 注入成功但 harvest 立即返回"没卡片",避免测试里跑真循环
      scripting: { executeScript: async () => [{ result: { ok: false, total: 0 } }] },
      alarms: { create: noop, onAlarm: { addListener: noop } },
      permissions: { request: async () => true },
    },
  };
  sandbox.globalThis = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(SRC, "utf8"), sandbox, { filename: SRC });
  return { sandbox, listeners, posts };
}

function sender(listeners) {
  return (msg) => new Promise((resolve) => {
    let done = false;
    for (const fn of listeners) {
      try {
        const ret = fn(msg, {}, (resp) => { if (!done) { done = true; resolve(resp); } });
        if (ret === true) return;   // 异步响应
      } catch (e) { /* 下一个监听器 */ }
    }
    setTimeout(() => { if (!done) { done = true; resolve(undefined); } }, 50);
  });
}

let passed = 0;
const failures = [];
function check(name, cond, extra) {
  if (cond) { passed += 1; console.log(`  PASS  ${name}`); }
  else { failures.push(name + (extra ? ` — ${extra}` : "")); console.log(`  FAIL  ${name}` + (extra ? ` — ${extra}` : "")); }
}

const JOB_TAB = { id: 7, url: "https://www.zhipin.com/web/geek/job?query=ai" };
const OTHER_TAB = { id: 8, url: "https://www.example.com/whatever" };

const LIST_PAYLOAD = {
  code: 0,
  zpData: {
    jobList: [
      {
        // 四字段齐全
        encryptJobId: "ok-1", jobName: "AI产品经理", brandName: "某智能科技",
        salaryDesc: "10-13K", cityName: "广州市",
        postDescription: "岗位职责\n1、深入洞察客户业务场景与痛点,联动销售完成方案讲解与落地。\n2、负责产品接入、调试与交付。",
      },
      {
        // 缺职位描述、缺工作地点
        encryptJobId: "bad-2", jobName: "HRBP", brandName: "某智能科技", salaryDesc: "8-12K",
      },
    ],
  },
};

(async () => {
  // ---------- 1. 只监听对应站点 ----------
  {
    const { sandbox } = makeSandbox([]);
    check("zhipin 判为岗位页", sandbox.isJobUrl("https://www.zhipin.com/web/geek/job") === true);
    check("zhaopin 判为岗位页", sandbox.isJobUrl("https://www.zhaopin.com/c/i/sou") === true);
    check("yupao 判为岗位页", sandbox.isJobUrl("https://www.yupao.com/job/1") === true);
    check("其他网站不监听", sandbox.isJobUrl("https://www.example.com/") === false);
    check("伪装的域名不监听", sandbox.isJobUrl("https://zhipin.com.evil.cn/") === false);
  }

  // ---------- 2. 四字段判定 ----------
  {
    const { sandbox } = makeSandbox([]);
    check("四字段齐全时 missing 为空",
      sandbox.missingOf({ title: "A", desc: "B", salary: "C", city: "D" }).length === 0);
    check("缺描述与地点被指出",
      sandbox.missingOf({ title: "A", salary: "C" }).join("/") === "职位描述/工作地点",
      sandbox.missingOf({ title: "A", salary: "C" }).join("/"));
    check("全空时四项都列出", sandbox.missingOf({}).length === 4);
  }

  // ---------- 3. 自动接管 + 四字段闸门 ----------
  {
    const { sandbox, listeners, posts } = makeSandbox([JOB_TAB, OTHER_TAB]);
    const send = sender(listeners);

    // 打开弹窗/加载时后台会 autoSync:只应接管岗位页,不接管其它页
    const st = await sandbox.autoSync();
    const status = await send({ type: "status" });
    check("自动接管岗位页", status && status.armed === true, JSON.stringify(status && status.armed));
    check("接管的是岗位页标签", status && status.platform === "boss", String(status && status.platform));
    check("自动同步默认开启", status && status.auto === true, String(status && status.auto));

    // 旁听期收到列表接口响应
    await send({ type: "jp_evt", kind: "resp", hit: true,
                 url: "https://www.zhipin.com/wapi/zpgeek/search/joblist.json?page=1",
                 page: JOB_TAB.url, json: LIST_PAYLOAD });
    const st2 = await send({ type: "status" });
    check("两条记录都进了缓冲", st2 && st2.buffered === 2, String(st2 && st2.buffered));

    // 详情接口响应:没有 cityName / salaryDesc。
    // 若当成新岗位入库,缓冲会多出一条永远缺字段的记录(实测就是这样卡住的),
    // 所以它只能用来补已有记录的描述。
    await send({ type: "jp_evt", kind: "resp", hit: true,
                 url: "https://www.zhipin.com/wapi/zpgeek/job/detail.json?securityId=x",
                 page: JOB_TAB.url,
                 json: { code: 0, zpData: { jobInfo: {
                   encryptJobId: "bad-2", jobName: "HRBP", brandName: "某智能科技",
                   postDescription: "岗位职责：负责招聘全流程交付,含面试安排、入职跟进与离职访谈,输出人力数据周报。",
                 } } } });
    const st3 = await send({ type: "status" });
    check("详情响应不会新增缓冲记录", st3 && st3.buffered === 2, String(st3 && st3.buffered));

    // 结束 → 补齐(harvest 桩返回无卡片)→ 上报
    const r = await send({ type: "disarm" });
    const body = posts.length ? posts[posts.length - 1].body : null;
    const titles = body ? body.records.map((x) => x.title) : [];
    check("只上报四字段齐全的那条", titles.length === 1 && titles[0] === "AI产品经理", JSON.stringify(titles));
    check("上报记录带完整描述",
      !!(body && body.records[0].desc && body.records[0].desc.includes("深入洞察")),
      JSON.stringify(body && body.records[0] && String(body.records[0].desc).slice(0, 20)));
    check("缺字段的记录被明确报出来(描述已补,仍缺地点/薪资)",
      !!(r && r.incomplete && r.incomplete.length === 1
        && r.incomplete[0].title === "HRBP"
        && !r.incomplete[0].missing.includes("职位描述")
        && r.incomplete[0].missing.includes("工作地点")),
      JSON.stringify(r && r.incomplete));
  }

  // ---------- 4. 没有岗位页时不接管 ----------
  {
    const { sandbox, listeners } = makeSandbox([OTHER_TAB]);
    const send = sender(listeners);
    await sandbox.autoSync();
    const status = await send({ type: "status" });
    check("只有非岗位页时不接管", status && status.armed === false, JSON.stringify(status && status.armed));
  }

  // ---------- 5. 关闭自动同步后不再接管 ----------
  {
    const { sandbox, listeners } = makeSandbox([JOB_TAB]);
    const send = sender(listeners);
    const off = await send({ type: "auto", enabled: false });
    check("可以关闭自动同步", off && off.auto === false, JSON.stringify(off));
    const status = await send({ type: "status" });
    check("关闭后不再接管岗位页", status && status.armed === false, JSON.stringify(status && status.armed));
  }

  console.log(`\n${passed} passed, ${failures.length} failed`);
  if (failures.length) {
    failures.forEach((f) => console.log("  - " + f));
    process.exit(1);
  }
})();
