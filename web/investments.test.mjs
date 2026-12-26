import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {test} from "node:test";
import {setImmediate} from "node:timers";
import {URL} from "node:url";
import vm from "node:vm";

const source = readFileSync(new URL("./dashboard.js",import.meta.url),"utf8")+"\n"+readFileSync(new URL("./investments.js", import.meta.url), "utf8");
const journalSource = readFileSync(new URL("./invest-journal.js", import.meta.url), "utf8");
const analyticsSource = readFileSync(new URL("./invest-analytics.js", import.meta.url), "utf8");
const app = readFileSync(new URL("./app.js", import.meta.url), "utf8");
const context = vm.createContext({});
vm.runInContext(source, context);
vm.runInContext(journalSource, context);
vm.runInContext(analyticsSource, context);
const {readRoute, renderInvestments, visibleAccount} = context.financeInvestments;

const price = (value, currency = "RUB") => ({value, currency});
const point = "2026-05-01T12:15:00Z";
const overview = {
  total: price("300000"),
  asOf: point,
  state: "ready",
  coverage: {known: 2, assessed: 2, excluded: []},
  accounts: [{id:"first", name:"Брокерский", state:"ready", total:price("200000"), daily:{amount:price("13")}},
    {id:"second", name:"ИИС <demo>", state:"ready", total:price("100000")}],
};

function render(route, extra = {}) {
  const view = {};
  renderInvestments(view, {overview, route:readRoute(route), ...extra});
  return view.innerHTML;
}

test("overview links to separately scoped capital and portfolio screens", () => {
  const initial = render("#invest");
  const detail = render("#invest/second", {portfolio: {
    id:"second", name:"ИИС <demo>", state:"ready", asOf:point,
    positions:[{instrumentUid:"asset", ticker:"DEMO", quantity:"2", currentPrice:price("20", "USD")}],
    balances:{money:[price("50")]},
  }});
  const combined = render("#invest/capital");
  assert.match(initial, /<h1[^>]*>Портфели<\/h1>/);
  assert.match(initial, /href="#invest\/capital"/);
  assert.match(combined, /<h1[^>]*>Мой капитал<\/h1>/);
  assert.match(combined, /href="#invest\/payouts"/);
  assert.doesNotMatch(detail, /300[^<]+000/);
  assert.match(initial, /href="#invest\/second"/);
  assert.match(initial, /За день · 13[^<]*₽/);
  assert.match(detail, /ИИС &lt;demo&gt;/);
  assert.match(detail, /DEMO/);
  assert.match(detail, /USD|\$/);
  assert.match(detail, /Нет данных об оценке/);
  assert.doesNotMatch(detail, /ИИС <demo>/);
});

test("allocation uses the scoped snapshot and does not turn its missing remainder into a class", () => {
  const scoped = { ...overview, classValues:{share:price("210000"), etf:price("30000"), bond:price("0")} };
  const markup = render("#invest/capital", {overview:scoped});
  assert.match(markup, /Состав портфеля/);
  assert.match(markup, /Акции/);
  assert.match(markup, /70[^<]*%/);
  assert.match(markup, /Распределено 80[^<]*% стоимости снимка/);
  assert.doesNotMatch(markup, /Прочие активы/);
});

test("capital and account allocation keep all five fields, fixed kopecks and expandable groups", () => {
  const entry={valuation:"2345678.9",cost:"2350000",priceGain:"-4321.1",instruments:[{label:"<Демо>"}]};
  const allocation={classes:{share:entry},sectors:{"Товары & услуги":entry}};
  const scoped={...overview,total:price("2345680.9"),classValues:{share:price(entry.valuation),cash:price("2"),bond:price("0")}};
  for(const route of ["#invest/capital","#invest/first"]){
    for(const mode of ["classes","sectors"]){
      const html=render(route,{overview:scoped,portfolio:{...scoped,id:"first",name:"Демо"},
        homeActivity:{allocation},homeFilters:{allocation:mode}});
      const table=html.split('class="home-allocation"')[1].split("</table>")[0];
      assert.equal((table.match(/scope="col"/g)||[]).length,5);
      assert.ok(table.includes(mode==="classes"?"Акции":"Товары &amp; услуги"));
      assert.match(table,/2\s345\s678,90\s₽/);
      assert.match(table,/2\s350\s000,00\s₽/);
      assert.match(table,/-4\s321,10\s₽/);
      assert.match(table,/&lt;0,1\s%/);
      assert.match(table,/&lt;Демо&gt;/);
      assert.doesNotMatch(table,/<meter/);
      if(mode==="classes") assert.match(table,/class="allocation-share">0\s%/);
    }
  }
});

test("a small positive allocation is consistent in the chart, caption and row",()=>{
  const scoped={...overview,total:price("1000000"),classValues:{share:price("10")}};
  const html=render("#invest/capital",{overview:scoped});
  assert.match(html,/Распределено &lt;0,1\s% стоимости снимка/);
  assert.match(html,/<span>&lt;0,1\s%<small>по классам активов/);
  assert.match(html,/class="allocation-share">&lt;0,1\s%/);
});

test("allocation keeps unknown returns and uncomputable weights distinct from zero",()=>{
  const scoped={...overview,classValues:{cash:price("-100"),share:price("300100")}};
  const html=render("#invest/capital",{overview:scoped,homeActivity:{allocation:{classes:{share:{cost:null,priceGain:null}}}}});
  assert.match(html,/Доли не рассчитаны/);
  assert.match(html,/class="allocation-share">—/);
  assert.doesNotMatch(html,/data-invest-ring/);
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

test("journal links retain account scope and CSV uses the same filters as the table", () => {
  const route = readRoute("#invest/operations/closed%2Faccount");
  assert.equal(route.account, "closed/account");
  assert.equal(route.journal, true);
  const filters = {account:route.account, from:"2026-06-01", to:"2026-06-30",
    instrument:"synthetic", kind:"OPERATION_TYPE_COUPON", state:"OPERATION_STATE_EXECUTED", page:"1"};
  const body = render("#invest/operations/closed%2Faccount", {filters, journal:{
    rows:[{date:"2026-06-12T09:30:00Z", type:"OPERATION_TYPE_COUPON", state:"OPERATION_STATE_EXECUTED",
      payment:price("21.50")}], coverage:[], total:1, limit:50, refresh:{state:"ready"},
  }});
  assert.match(body, /Журнал операций/);
  assert.match(body, /Купон/);
  assert.match(body, /operations\.csv\?[^"]*account=closed%2Faccount[^"]*kind=OPERATION_TYPE_COUPON/);
  assert.match(body, /Брокерский отчёт/);
});

test("historical analytics retain account scope and distinguish quote gaps from missing FX", () => {
  const route = readRoute("#invest/analytics/second");
  assert.equal(route.account, "second");
  assert.equal(route.analytic, "analytics");
  const filters = {from:"2026-06-01", to:"2026-06-03"};
  const markup = render("#invest/analytics/second", {analyticsFilters:filters, analytics:{
    series:{firstReliable:"2026-06-01", points:[{date:"2026-06-01",value:"100"},
      {date:"2026-06-02",value:null,reason:"missing_quote"}, {date:"2026-06-03",value:null,reason:"missing_fx"}]},
    benchmark:{points:[]}, returns:{profit:null, profitReason:"incomplete_valuation", xirr:{}, twr:{}},
    composition:[], realized:[], incompleteBasis:[], instruments:{}, flows:[],
  }});
  assert.match(markup, /href="#invest\/payouts\/second"/);
  assert.match(markup, /Нет цены закрытия/);
  assert.match(markup, /Нет курса ЦБ/);
  assert.match(markup, /aria-label="Дневная стоимость/);
  assert.match(markup, /value="second" selected/);
  assert.equal(context.financeAnalytics.defaultFilters(new Date("2026-06-20T11:00Z"), "year").from, "2026-01-01");
});

test("payouts show unknown coverage and label canceled announcements", () => {
  const markup = render("#invest/payouts", {analyticsFilters:{from:"2026-06-01", to:"2026-06-30"}, analytics:{
    posted:[], postedCoverage:"unconfirmed", regularTotals:{}, taxTotals:{},
    announced:[{date:"2026-06-04",sourceTime:"2026-06-01",instrument:"<demo>",kind:"dividend",status:"canceled"}],
  }});
  assert.match(markup, /Покрытие журнала за период не подтверждено/);
  assert.match(markup, /Отменено/);
  assert.match(markup, /Дата реестра/);
  assert.match(markup, /&lt;demo&gt;/);
  assert.doesNotMatch(markup, /За выбранный период записей нет/);
});

test("live quote ignores older responses for the same instrument", async () => {
  const requests = [];
  const target = {hidden:true, textContent:""};
  const quoteContext = vm.createContext({byId:() => target, dialog:{open:true}, liveInstrument:"asset", liveQuoteRequest:0,
    checkTime:{format:() => "12:00"}, fetch:() => new Promise(resolve => requests.push(resolve))});
  const quoteFunction = app.slice(app.indexOf("async function updateLiveQuote()"), app.indexOf("async function readInvestPortfolio"));
  vm.runInContext(quoteFunction, quoteContext);
  const earlier = quoteContext.updateLiveQuote(), later = quoteContext.updateLiveQuote();
  const response = value => ({ok:true, json:async () => ({quote:{value,at:point}})});
  requests[1](response("200"));
  await later;
  requests[0](response("100"));
  await earlier;
  assert.match(target.textContent, /200/);
  assert.equal(target.hidden, false);
});

test("applying a filter updates CSV URL even when the table stays empty", async () => {
  const elements = new Map(), handlers = new Map();
  const element = id => {
    if (!elements.has(id)) elements.set(id, {addEventListener(){}});
    return elements.get(id);
  };
  const document = {querySelector:element, getElementById:element, querySelectorAll:() => [],
    addEventListener:(name, handler) => handlers.set(name, handler)};
  const browser = vm.createContext({document, window:{addEventListener(){}}, location:{hash:"#invest/operations"},
    FormData:class {constructor(element) { return new Map(Object.entries(element.fields)); }},
    fetch:async url=>({ok:true,json:async()=>url==="/api/invest/overview" ? overview
      : {rows:[],coverage:[],total:0,limit:50,refresh:{state:"idle"},operations:[],series:[]}}),
    setInterval(){}});
  vm.runInContext(source, browser);
  vm.runInContext(journalSource, browser);
  vm.runInContext(app, browser);
  await new Promise(resolve=>setImmediate(resolve));
  assert.doesNotMatch(element("#view").innerHTML, /kind=OPERATION_TYPE_BUY/);
  handlers.get("submit")({preventDefault(){}, target:{id:"invest-journal-filters", fields:{
    from:"2026-04-01",to:"2026-04-30",account:"",kind:"OPERATION_TYPE_BUY",
  }}});
  await new Promise(resolve=>setImmediate(resolve));
  assert.match(element("#view").innerHTML, /operations\.csv\?[^"]*from=2026-04-01[^"]*kind=OPERATION_TYPE_BUY/);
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

test("scope settings hide closed and unsupported accounts but keep active failures",()=>{
  assert.equal(visibleAccount({state:"closed",status:"ACCOUNT_STATUS_CLOSED"},false),false);
  assert.equal(visibleAccount({state:"unsupported",status:"ACCOUNT_STATUS_OPEN"},false),false);
  assert.equal(visibleAccount({state:"unavailable",status:"ACCOUNT_STATUS_OPEN"},false),true);
  assert.equal(visibleAccount({state:"closed",status:"ACCOUNT_STATUS_CLOSED"},true),true);
});

test("app opens a deep portfolio link while CSV polling leaves the investments view in place", async () => {
  const elements = new Map();
  const handlers = new Map();
  const timers = [];
  const get = id => {
    if (!elements.has(id)) elements.set(id, {addEventListener(){}, focus(){}, querySelectorAll:()=>[], contains:()=>false});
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
  vm.runInContext(journalSource, browser);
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

async function openInvestmentApp(hash, responses) {
  const elements = new Map();
  const intervals = new Map();
  const element = id => {
    if (!elements.has(id)) {
      elements.set(id, {writes:0, addEventListener(){}, focus(){}, querySelectorAll:()=>[], contains:()=>false,
        get innerHTML(){ return this.content; },
        set innerHTML(value){ this.content=value; this.writes++; }});
    }
    return elements.get(id);
  };
  const document = {querySelector:element, getElementById:element, querySelectorAll:() => [], addEventListener(){}};
  const fetch = async (url, options) => {
    const lookup = url === "/api/invest/refresh" ? (options?.method || "GET") + " " + url : url;
    const response = responses[lookup] || {data:{operations:[], series:[], state:"waiting"}};
    return {ok:(response.status || 200) < 400, status:response.status || 200, json:async () => response.data};
  };
  const browser = vm.createContext({document, location:{hash}, window:{addEventListener(){}}, fetch,
    setInterval:(handler, delay) => intervals.set(delay, handler)});
  vm.runInContext(source, browser);
  vm.runInContext(journalSource, browser);
  vm.runInContext(app, browser);
  await new Promise(resolve => setImmediate(resolve));
  return {view:element("#view"), status:element("invest-job-status"), poll:intervals.get(1800),
    refresh:()=>browser.refreshInvestments()};
}

test("a local connection failure keeps the partial total and does not rerender an identical error", async () => {
  const responses = {"/api/invest/overview":{data:{...overview, state:"partial", version:2}}};
  const {view, poll} = await openInvestmentApp("#invest", responses);
  responses["/api/invest/overview"] = {status:503};
  await poll();
  assert.match(view.innerHTML, /Подтверждённый подытог/);
  assert.doesNotMatch(view.innerHTML, /Последняя полная оценка/);
  const writes = view.writes;
  await poll();
  assert.equal(view.writes, writes);
});

test("failed portfolio detail preserves a successful overview", async () => {
  const responses = {"/api/invest/overview":{data:{...overview, version:1}},
    "/api/invest/portfolio?account=second":{status:503}};
  const {view} = await openInvestmentApp("#invest/second", responses);
  assert.match(view.innerHTML, /300[^<]*000[^<]*₽/);
  assert.match(view.innerHTML, /Данные портфеля недоступны/);
});

test("cold start waits for publication before showing an account as missing", async () => {
  const responses = {"/api/invest/overview":{data:{state:"loading", version:0, accounts:[]}},
    "/api/invest/portfolio?account=second":{status:404}};
  const {view, poll} = await openInvestmentApp("#invest/second", responses);
  assert.match(view.innerHTML, /Загружаем данные портфеля/);
  assert.doesNotMatch(view.innerHTML, /Портфель не найден/);
  responses["/api/invest/overview"] = {data:{state:"empty", version:1, accounts:[]}};
  await poll();
  assert.match(view.innerHTML, /Портфель не найден/);
});

test("an account-list failure does not confirm that the linked portfolio is absent", async () => {
  const responses = {"/api/invest/overview":{data:{state:"error", error:"timeout", version:1, accounts:[]}},
    "/api/invest/portfolio?account=second":{status:404}};
  const {view} = await openInvestmentApp("#invest/second", responses);
  assert.match(view.innerHTML, /Данные портфеля недоступны/);
  assert.doesNotMatch(view.innerHTML, /Портфель не найден/);
});

test("successful polling does not erase a failed manual refresh", async () => {
  const responses = {"/api/invest/overview":{data:{...overview, version:1}},
    "POST /api/invest/refresh":{status:503}};
  const {status, refresh, poll} = await openInvestmentApp("#invest", responses);
  await refresh();
  await poll();
  assert.equal(status.textContent, "Не удалось запросить обновление");
});

test("history covers completed Moscow days including leap day and preserves gaps",()=>{
  const {historyRange,samples,trend,graph}=context.financeDashboard;
  const range=historyRange(new Date("2024-02-29T21:00:00Z"));
  assert.equal(range.to,"2024-02-29");
  assert.equal(range.from,"2023-12-01");
  const series={...range,points:[{date:"2024-02-27",value:"0"},{date:range.to,value:"23.01"}]};
  const rows=samples(series,3);
  assert.deepEqual(Array.from(rows,r=>r.value),[0,null,23.01]);
  assert.match(trend(rows,1),/Нет оценки/);
  assert.doesNotMatch(trend(rows,2),/%/);
  const html=graph(series,3,"23,01","Стоимость");
  assert.match(html,/Есть пропуски/);
  assert.doesNotMatch(html,/stroke-linejoin/);
  assert.match(graph({error:true},7,"—","Стоимость"),/временно недоступна/);
  assert.doesNotMatch(render("#invest",{overview:{state:"disconnected"}}),/Загружаем/);
});

test("home forecasts use holdings, separate currencies and skip canceled or defaulted amounts",()=>{
  const item={kind:"coupon",date:"2026-12-27",label:"<demo>",amount:price("3"),snapshotEstimate:price("30")};
  const upcoming=[item,{...item,snapshotEstimate:price("5","USD")},{...item,status:"default"},
    {...item,status:"canceled"},{...item,snapshotEstimate:null},{...item,kind:"redemption"}];
  const actual=context.financeDashboard.payouts({upcoming},"",m=>m?m.value+" "+m.currency:"—");
  assert.match(actual,/class="sum">30 RUB · 5 USD</);
  assert.match(actual,/часть сумм неизвестна/);
  assert.match(actual,/&lt;demo&gt;/);
  assert.doesNotMatch(actual,/<demo>/);
  assert.equal(context.financeDashboard.forecasts({upcoming}).length,4);
});

test("settings has its own route and partial capital has no misleading account weights",()=>{
  assert.equal(readRoute("#settings").section,"settings");
  const html=render("#invest",{overview:{...overview,state:"partial"}});
  assert.match(html,/Подтверждённый подытог/);
  assert.doesNotMatch(html,/<progress/);
});

test("calendar distinguishes missing issuer coverage and saved announcements",()=>{
  const activity={issuerCoverage:{checked:0,total:3},refresh:{state:"error"},upcoming:[]};
  const empty=render("#invest",{homeActivity:activity});
  assert.match(empty,/Не удалось обновить все объявления/);
  assert.match(empty,/Данных для полного прогноза пока нет/);
  assert.doesNotMatch(empty,/Ближайших дивидендов и купонов нет/);
  activity.upcoming.push({date:"2026-11-22",kind:"coupon",label:"Демо"});
  assert.match(render("#invest",{homeActivity:activity}),/Показаны сохранённые события/);
});

test("journal search includes the original name and detail uses the matching account",()=>{
  const row={account:"second",name:"<Название>",ticker:"TEST",type:"OPERATION_TYPE_BUY",
    date:point,price:price("5"),payment:price("-15"),quantity:"3",commission:price("-0.1")};
  const html=render("#invest/operations",{filters:context.financeJournal.defaultFilters(),journal:{rows:[row]}});
  assert.match(html,/data-search="&lt;Название&gt; TEST ИИС &lt;demo&gt;"/);
  const details=context.financeJournal.operationDetails(row,overview.accounts);
  assert.match(details,/ИИС &lt;demo&gt;/);
  assert.match(details,/Количество<\/dt><dd>3/);
  assert.match(details,/Комиссия<\/dt><dd>-0\.1 RUB/);
  assert.doesNotMatch(html+details,/<Название>/);
});

test("privacy invalidates pending operation and subscription details even after unmasking",async()=>{
  const elements=new Map(),handlers=new Map();
  let opened=0;
  const element=id=>{
    if(!elements.has(id))elements.set(id,{addEventListener(){},focus(){},showModal(){opened++;}});
    return elements.get(id);
  };
  const document={querySelector:element,getElementById:element,querySelectorAll:()=>[],
    addEventListener:(name,fn)=>handlers.set(name,fn)};
  const browser=vm.createContext({document,location:{hash:"#settings"},window:{addEventListener(){}},
    financeSubscriptionReview:{editor:()=>"private"},financeSpending:{operationDetails:()=>"private"},
    setInterval(){},fetch:async()=>({ok:true,json:async()=>({operations:[],series:[]})})});
  vm.runInContext(source,browser);
  vm.runInContext(app,browser);
  await new Promise(resolve=>setImmediate(resolve));
  const details=[browser.openSubscription("id"),browser.showOperation(1)];
  const button={id:"privacy",dataset:{}};
  const toggle=()=>handlers.get("click")({target:{closest:selector=>selector==="button"?button:null}});
  toggle();
  toggle();
  await Promise.all(details);
  assert.equal(opened,0);
  assert.equal(element("details").innerHTML,"");
});

test("replenishment percentages preserve manual edits and sum exactly", () => {
  const plan = vm.createContext({});
  vm.runInContext(readFileSync(new URL("./replenishment.js",import.meta.url),"utf8"), plan);
  const {parse,balance,render,badge} = plan.financePlan;
  assert.equal(parse("12,3456"),123456);
  for (const wrong of ["100.1","1e2","", "-1","0.00001"]) assert.ok(Number.isNaN(parse(wrong)));
  const weights = balance([123456,10,10,10],new Set([0]));
  assert.equal(weights[0],123456);
  assert.equal(weights.reduce((sum,n)=>sum+n),1000000);
  assert.equal(balance([200,300],new Set([0,1])),null);
  assert.equal(badge({state:"empty"}),"");
  assert.match(render({state:"sync",pending:true,lastOrders:[{created:point,ticker:"<script>",state:"UNKNOWN",lots:1,done:0}]}),/&lt;script&gt;/);
  assert.doesNotMatch(render({state:"ready",name:"<demo>",role:"stocks",rows:[],orders:[],total:1,asOf:point}),/Да, купить|<demo>/);
});

test("strategy remains editable with empty budget or unavailable valuation", () => {
  const ctx = vm.createContext({});
  vm.runInContext(readFileSync(new URL("./replenishment.js",import.meta.url),"utf8"),ctx);
  const {render,badge,balance}=ctx.financePlan;
  const html=render({state:"empty",rows:[],accountNames:["a","b","c","d"],candidates:[{ticker:"<x>"}]});
  assert.match(html,/Разобрать позиции/);
  assert.match(html,/&lt;x&gt;/);
  assert.match(html,/Счетов в стратегии · 4/);
  assert.match(badge({state:"empty",new:1}),/Вне стратегии · 1/);
  assert.match(render({state:"valuation",account:"a"}),/Управлять стратегией/);
  assert.doesNotMatch(html,/Докупить по стратегии/);
  assert.deepEqual(Array.from(balance([30000,500000,500000],new Set([0]))),[30000,485000,485000]);
});
