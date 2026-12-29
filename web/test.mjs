import assert from "node:assert/strict";
import {webcrypto} from "node:crypto";
import {readFileSync} from "node:fs";
import {test} from "node:test";
import {setImmediate} from "node:timers";
import {URL, URLSearchParams} from "node:url";
import vm from "node:vm";

const app = readFileSync(new URL("./app.js", import.meta.url), "utf8");
const access = readFileSync(new URL("../toinex/access.js", import.meta.url), "utf8");
const investments = readFileSync(new URL("./investments.js", import.meta.url), "utf8");
const spending = readFileSync(new URL("./spending.js", import.meta.url), "utf8");
const receipt = {state:"ok", bridge_seen:new Date().toISOString(), start:"2026-12-07",
  end:"2026-12-13", last_success:"2026-12-13T12:30:00+03:00"};

test("PIN auto-submit uses only the current form and sends one request per attempt", async () => {
  const content = {
    replaceChildren() { this.form = null; },
    append(form) { form.parentNode = this; this.form = form; }
  };
  const requests = [];
  const document = {
    querySelector: selector => selector === "#content" ? content : {},
    addEventListener() {},
    createElement(tag) {
      if (tag === "input") return {
        focus() {},
        get validity() { return {valid: new RegExp(`^(?:${this.pattern})$`).test(this.value)}; }
      };
      if (tag !== "form") return {tag, append(input) { this.input = input; }};
      return {
        elements: [],
        append(child) {
          if (child.tag === "h1") return;
          const field = child.input ?? child;
          if (field.name) this.elements[field.name] = field;
          this.elements.push(field);
        },
        querySelector() { return this.elements[0]; },
        requestSubmit() { this.onsubmit({preventDefault() {}}); }
      };
    }
  };
  const context = vm.createContext({
    document, window: {addEventListener() {}}, crypto: webcrypto, setInterval() {},
    FormData: class {
      constructor(form) { return new Map([["pin", form.elements.pin.value]]); }
    },
    async fetch(url, options) {
      if (url === "/access/start") return {ok: true, json: async () => ({mode: "pin", step: "initial"})};
      requests.push(options.headers["X-Step"]);
      if (requests.length === 1) return {ok: false, status: 401, json: async () => ({step: "retry"})};
      throw new Error("offline");
    }
  });
  vm.runInContext(access, context);
  await new Promise(resolve => setImmediate(resolve));
  const {form} = content;
  const pin = form.elements.pin;
  assert.equal(pin.inputMode, "numeric");
  assert.ok(pin.maxLength > 6, "an overlong paste must not be truncated to a valid PIN");
  for (const value of ["", "1", "12345", "12345x", "1234567"]) {
    pin.value = value;
    pin.oninput({});
  }
  assert.equal(requests.length, 0);
  pin.value = "123456";
  pin.oninput({});
  assert.equal(form.elements.at(-1).disabled, true);
  pin.onchange({});
  form.requestSubmit();
  form.requestSubmit();
  assert.deepEqual(requests, ["initial"]);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(pin.value, "");
  pin.value = "654321";
  pin.onchange({});
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(requests, ["initial", "retry"]);
  assert.equal(pin.value, "");
  assert.equal(pin.disabled, false);
  pin.value = "123456";
  document.hidden = true;
  pin.oninput({});
  document.hidden = false;
  form.parentNode = null;
  pin.oninput({});
  assert.equal(requests.length, 2);
});

async function screen(sync, snapshot = {operations:[], series:[]}, hash = "#subscriptions") {
  const elements = new Map();
  const element = id => {
    if (!elements.has(id)) elements.set(id, {addEventListener(){}, showModal(){}});
    return elements.get(id);
  };
  const document = {getElementById:element, querySelector:element, querySelectorAll:()=>[], addEventListener(){}};
  const overview = {coverage:{state:"unconfirmed"},categories:[],merchants:[],buckets:[],options:{accounts:[],currencies:["RUB"]}};
  const context = vm.createContext({document, URLSearchParams, window:{addEventListener(){}}, location:{hash},
    fetch:async url=>({ok:true, json:async ()=>url==="/api/sync"?sync:url.startsWith("/api/spend/overview?")?overview:snapshot}), setInterval(){}});
  vm.runInContext(investments, context);
  vm.runInContext(spending, context);
  vm.runInContext(app, context);
  await new Promise(resolve=>setImmediate(resolve));
  return {element, showSeries:id=>context.showSeries(id)};
}

test("coverage shows both dates of the latest successful export", async () => {
  const {element} = await screen(receipt);
  assert.match(element("coverage").textContent, /07\.12\.2026.*13\.12\.2026/);
  assert.match(element("coverage").textContent, /12:30/);
});

test("a missing receipt reports an unverified interval", async () => {
  const {element} = await screen({state:"waiting", last_success:null, start:null, end:null});
  assert.doesNotMatch(element("coverage").textContent, /\d\d[.:]\d\d/);
  assert.ok(element("coverage").textContent.trim());
});

test("helper disconnection leaves the last login problem visible", async () => {
  const {element} = await screen({...receipt, state:"login", problem:"Требуется вход в Т-Банк",
    bridge_seen:"2000-01-01T00:00:00Z"});
  assert.match(element("sync-state").textContent, /Требуется вход/);
  assert.match(element("sync-state").textContent, /помощника Chrome/);
});

test("subscription detail, last price and monthly total preserve the source currency", async () => {
  const transaction = {occurred:"2026-12-07T10:00:00", currency:"USD", account:"Card", merchant:"Music",
    status:"Ок", category:"Music", in_analytics:1};
  const snapshot = {operations:[{...transaction,id:1,cents:-500},{...transaction,id:2,cents:-1500}],
    series:[{id:"music", operations:[1,2], label:"Music", confidence:"На проверку", cadence:"месяц", status:"confirmed"}]};
  const {element, showSeries} = await screen(receipt, snapshot);
  assert.match(element("#view").innerHTML, /class="big">15\s+USD</);
  showSeries("music");
  assert.match(element("details").innerHTML, /Списано по серии: 20\s+USD/);
  snapshot.series[0].status = "candidate";
  const list = await screen(receipt, snapshot);
  assert.match(list.element("#view").innerHTML, /<b>15\s+USD<\/b>/);
});

test("spending overview counts candidates with either reason", async () => {
  const snapshot = {operations:[{id:1, occurred:"2026-12-01T12:00:00", account:"Cash", currency:"RUB",
    status:"Ок", merchant:"Cinema", category:"Cinema", in_analytics:1, cents:-1200}],
    series:[{id:"cinema", operations:[1], label:"Cinema", confidence:"На проверку", cadence:"месяц", status:"candidate"}]};
  const {element} = await screen(receipt, snapshot, "#spending");
  assert.match(element("#view").innerHTML, /Серий в очереди: 1</);
});

test("a failed correction stays in history but stays out of subscription amounts", async () => {
  const base = {currency:"USD", account:"Card", merchant:"Music", category:"Music", in_analytics:1};
  const valid = {...base, id:1, occurred:"2026-11-07T10:00:00", status:"Ок", cents:-500};
  const failed = {...base, id:2, occurred:"2026-12-07T10:00:00", status:"Ошибка", cents:-1500};
  const subscription = {id:"music", operations:[1,2], label:"Music", confidence:"На проверку",
    cadence:"месяц", status:"confirmed"};
  const both = await screen(receipt, {operations:[valid,failed],series:[subscription]});
  both.showSeries("music");
  assert.match(both.element("#view").innerHTML, /class="big">5\s+USD/);
  assert.match(both.element("details").innerHTML, /Списано по серии: 5\s+USD/);
  assert.match(both.element("details").innerHTML, /Ошибка/);

  const onlyFailed = await screen(receipt, {
    operations:[failed], series:[{...subscription,operations:[2],status:"candidate"}]
  });
  onlyFailed.showSeries("music");
  assert.match(onlyFailed.element("#view").innerHTML, /Нет успешных списаний/);
  assert.match(onlyFailed.element("details").innerHTML, /Списано по серии: 0\s+USD/);
});
