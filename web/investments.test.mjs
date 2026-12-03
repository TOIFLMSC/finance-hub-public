import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {test} from "node:test";
import {setImmediate} from "node:timers";
import {URL} from "node:url";
import vm from "node:vm";

const source = readFileSync(new URL("./investments.js", import.meta.url), "utf8");
const app = readFileSync(new URL("./app.js", import.meta.url), "utf8");
const context = vm.createContext({});
vm.runInContext(source, context);
const {readRoute, renderInvestments} = context.financeInvestments;

const price = (value, currency = "RUB") => ({value, currency});
const point = "2026-05-01T12:15:00Z";
const overview = {
  total: price("300000"),
  asOf: point,
  state: "ready",
  coverage: {known: 2, assessed: 2, excluded: []},
  accounts: [{id:"first", name:"Брокерский", state:"ready", total:price("200000")},
    {id:"second", name:"ИИС <demo>", state:"ready", total:price("100000")}],
};

function render(route, extra = {}) {
  const view = {};
  renderInvestments(view, {overview, route:readRoute(route), ...extra});
  return view.innerHTML;
}

test("portfolio route keeps aggregate header and changes the detail rows", () => {
  const initial = render("#invest");
  const detail = render("#invest/second", {portfolio: {
    id:"second", name:"ИИС <demo>", state:"ready", asOf:point,
    positions:[{instrumentUid:"asset", ticker:"DEMO", quantity:"2", currentPrice:price("20", "USD")}],
    balances:{money:[price("50")]},
  }});
  const header = html => html.match(/<section class="invest-hero"[^>]*>[\s\S]*?<\/section>/)[0];
  assert.equal(header(initial), header(detail));
  assert.match(initial, /href="#invest\/second"/);
  assert.match(detail, /ИИС &lt;demo&gt;/);
  assert.match(detail, /DEMO/);
  assert.match(detail, /USD|\$/);
  assert.match(detail, /Нет данных об оценке/);
  assert.doesNotMatch(detail, /ИИС <demo>/);
});

test("direct links and unknown account keep an explicit route", () => {
  assert.equal(readRoute("#invest/a%2Fb").account, "a/b");
  assert.equal(readRoute("#invest/%bad").invalid, true);
  assert.equal(readRoute("#subscriptions").section, "subscriptions");
  for (const hash of ["", "#spend", "#spending"]) assert.equal(readRoute(hash).section, "spend");
  const unknown = render("#invest/nonexistent", {missing:true});
  assert.match(unknown, /Портфель не найден/);
  assert.match(unknown, /href="#invest"/);
});

test("partial and stale states distinguish unavailable amounts and preserved totals", () => {
  const partial = render("#invest", {overview:{state:"partial", total:null, accounts:[],
    coverage:{known:2, assessed:1, excluded:[{id:"first", reason:"rate_limit"}]}}});
  assert.match(partial, /Частичные данные/);
  assert.match(partial, /1 из 2/);
  assert.match(partial, /Ограничение частоты запросов/);
  assert.match(partial, /Нет данных/);
  const stale = render("#invest", {overview:{...overview, state:"stale"}});
  assert.match(stale, /Последняя полная оценка/);
  assert.match(stale, /15:15/);
  const zero = render("#invest", {overview:{...overview, total:price("0")}});
  assert.match(zero, /0[^<]*₽/);
});

test("app opens a deep portfolio link while CSV polling leaves the investments view in place", async () => {
  const elements = new Map();
  const handlers = new Map();
  const timers = [];
  const get = id => {
    if (!elements.has(id)) elements.set(id, {addEventListener(){}, focus(){}});
    return elements.get(id);
  };
  const window = {addEventListener:(event, handler) => handlers.set(event, handler), scrollTo(){}};
  const document = {querySelector:get, getElementById:get, querySelectorAll:() => [], addEventListener(){}};
  const location = {hash:"#invest/second"};
  let csvStatus = {state:"waiting"};
  const fetch = async url => {
    const result = {
      "/api/invest/overview": {...overview, version:1},
      "/api/invest/portfolio?account=second": {id:"second", name:"ИИС", state:"ready", version:1,
        positions:[{instrumentUid:"integration", ticker:"PORTFOLIO-ONLY"}]},
      "/api/sync": csvStatus,
      "/api/snapshot": {operations:[], series:[]},
    };
    return {ok:true, json:async () => result[url]};
  };
  const browser = vm.createContext({document, window, location, fetch,
    setInterval:(handler, delay) => timers.push({handler, delay})});
  vm.runInContext(source, browser);
  vm.runInContext(app, browser);
  await new Promise(resolve => setImmediate(resolve));
  const before = get("#view").innerHTML;
  assert.match(before, /PORTFOLIO-ONLY/);
  assert.equal(get("spend-controls").hidden, true);
  csvStatus = {...csvStatus, last_success:point};
  await timers.find(timer => timer.delay === 10000).handler();
  assert.equal(get("#view").innerHTML, before);
  location.hash = "#subscriptions";
  handlers.get("hashchange")();
  assert.match(get("#view").innerHTML, /Регулярные платежи/);
  assert.equal(get("spend-controls").hidden, false);
});
