// 拦截器回归测试:在类浏览器沙箱里**真实加载** interceptor.js,
// 用相对路径调用 XHR/fetch,断言能被识别并回传。
//
// 存在的理由:上一轮"拦截器共送来 0 个响应"的根因就是旧正则要求 URL 里含
// `zhipin.com`,而站点实际用相对路径 `/wapi/zpgeek/search/joblist.json` 调接口。
// 这个测试在修复前会失败,修复后通过。
//
// 运行:node tests/interceptor_test.js
"use strict";

const fs = require("fs");
const path = require("path");
const vm = require("vm");

const SRC = path.join(__dirname, "..", "web", "extension", "interceptor.js");
const LINK = "https://www.zhipin.com/web/geek/job?query=python&city=101250100";

function makeXHR() {
  class FakeXHR {
    constructor() {
      this._listeners = {};
      this.responseType = "";
      this.responseText = "";
      this.response = null;
    }
    open(method, url) { this._url = url; }
    send() {
      setTimeout(() => {
        for (const fn of this._listeners.load || []) fn();
      }, 0);
    }
    addEventListener(type, fn) {
      (this._listeners[type] = this._listeners[type] || []).push(fn);
    }
  }
  return FakeXHR;
}

function makeSandbox() {
  const messages = [];
  const pageLocation = {
    href: LINK,
    origin: new URL(LINK).origin,
  };
  const win = {
    location: pageLocation,
    postMessage: (data, origin) => messages.push({ data, origin }),
  };
  win.top = win;

  const sandbox = {
    window: win,
    location: pageLocation,
    XMLHttpRequest: makeXHR(),
    URL,
    JSON,
    setTimeout,
    clearTimeout,
    console,
    // fetch 由各用例自行注入
  };
  sandbox.globalThis = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(SRC, "utf8"), sandbox, { filename: SRC });
  return { sandbox, win, messages };
}

const tick = () => new Promise((r) => setTimeout(r, 20));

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

(async () => {
  // ---------- 1. 心跳 ----------
  {
    const { messages } = makeSandbox();
    await tick();
    const hooks = messages.filter((m) => m.data && m.data.kind === "hook");
    check("document_start 发出钩子心跳", hooks.length >= 1, `实际 ${hooks.length} 条`);
    check("心跳带 __jp_api 标记(relay 靠它识别)",
      hooks.every((m) => m.data.__jp_api === 1));
  }

  // ---------- 2. XHR + 相对路径(本次修复的核心回归) ----------
  {
    const { sandbox, messages } = makeSandbox();
    const xhr = new sandbox.XMLHttpRequest();
    xhr.open("GET", "/wapi/zpgeek/search/joblist.json?page=1&pageSize=30");
    xhr.responseText = JSON.stringify({
      code: 0,
      zpData: { jobList: [{ jobName: "Python 后端", brandName: "某公司", salaryDesc: "15-25K" }] },
    });
    xhr.send();
    await tick();

    const hits = messages.filter((m) => m.data.kind === "resp" && m.data.hit);
    check("相对路径 XHR 被识别为岗位接口", hits.length === 1, `实际 ${hits.length} 条`);
    if (hits.length === 1) {
      const d = hits[0].data;
      check("回传绝对地址(便于排查)", String(d.url).startsWith("https://www.zhipin.com/"), d.url);
      check("回传结构化 JSON", d.json && Array.isArray(d.json.zpData.jobList));
    }
  }

  // ---------- 3. 绝对路径同样命中 ----------
  {
    const { sandbox, messages } = makeSandbox();
    const xhr = new sandbox.XMLHttpRequest();
    xhr.open("GET", "https://www.zhipin.com/wapi/zpgeek/search/joblist.json?page=2");
    xhr.responseText = '{"code":0,"zpData":{"jobList":[]}}';
    xhr.send();
    await tick();
    const hits = messages.filter((m) => m.data.kind === "resp" && m.data.hit);
    check("绝对路径 XHR 也命中", hits.length === 1, `实际 ${hits.length} 条`);
  }

  // ---------- 4. 非岗位接口不误报为命中 ----------
  {
    const { sandbox, messages } = makeSandbox();
    const xhr = new sandbox.XMLHttpRequest();
    xhr.open("GET", "/wapi/zpuser/wap/getUserInfo.json");
    xhr.responseText = '{"code":0,"zpData":{"name":"x"}}';
    xhr.send();
    await tick();
    const hits = messages.filter((m) => m.data.kind === "resp" && m.data.hit);
    check("用户信息接口不被当成岗位接口", hits.length === 0, `误命中 ${hits.length} 条`);
    check("但仍上报诊断(否则无法定位)",
      messages.some((m) => m.data.kind === "resp" && m.data.hit === false));
  }

  // ---------- 5. fetch 路径 ----------
  {
    const { sandbox, messages } = makeSandbox();
    sandbox.window.fetch = (input) => {
      const body = '{"code":0,"zpData":{"jobList":[{"jobName":"SRE"}]}}';
      return Promise.resolve({
        clone: () => ({ text: () => Promise.resolve(body) }),
        url: input,
      });
    };
    // 重新加载,让 fetch 钩子包住新的实现
    vm.runInContext(fs.readFileSync(SRC, "utf8"), sandbox);
    sandbox.window.__jpHooked = false;
    vm.runInContext(fs.readFileSync(SRC, "utf8"), sandbox);

    await sandbox.window.fetch("/wapi/zpgeek/joblist?page=1");
    await tick();

    const hits = messages.filter((m) => m.data.kind === "resp" && m.data.hit);
    check("fetch 相对路径命中", hits.length >= 1, `实际 ${hits.length} 条`);
  }

  // ---------- 6. 重复注入:心跳照发,但钩子不重复包 ----------
  {
    const { sandbox, messages } = makeSandbox();
    const firstFetch = sandbox.window.fetch;
    await tick();
    const before = messages.filter((m) => m.data.kind === "hook").length;
    vm.runInContext(fs.readFileSync(SRC, "utf8"), sandbox);
    await tick();
    const after = messages.filter((m) => m.data.kind === "hook").length;

    check("重复注入仍会补发心跳(证明钩子在)", after > before, `${before} -> ${after}`);
    check("重复注入不重复包 fetch", sandbox.window.fetch === firstFetch);
    check("重复注入不重复包 XHR.send",
      !String(sandbox.XMLHttpRequest.prototype.send).includes("__jpUrl__2"));
  }

  console.log(`\n${passed} passed, ${failures.length} failed`);
  if (failures.length) {
    console.log("失败项:");
    failures.forEach((f) => console.log("  - " + f));
    process.exit(1);
  }
})();