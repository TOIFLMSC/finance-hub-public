import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {test} from "node:test";
import {URL, URLSearchParams} from "node:url";
import vm from "node:vm";

const context = vm.createContext({URLSearchParams});
vm.runInContext(readFileSync(new URL("./spending.js", import.meta.url),"utf8"), context);
const {filters, link, render, operationDetails} = context.financeSpending;
const selection = {start:"2026-11-01",end:"2026-11-15",currency:"USD",account:"Card/Example",mode:"all"};
const summary = {gross:null, net:null, refunds:null, coverage:{state:"unconfirmed"}, unconfirmed:2,
  categories:[], merchants:[], buckets:[], comparison:null, options:{accounts:["Card/Example"], currencies:["USD"]},
  estimated:{gross:1200, count:2, buckets:[], merchants:[], categories:[{key:"Music & media", gross:1200, net:1200}]} };

test("unknown settlements stay separate from confirmed totals and counts", () => {
  const markup = render({section:"spend"}, {selection, summary}, 2);
  assert.match(markup, /Подтверждённая сумма недоступна/);
  assert.match(markup, /Оценка списаний по дате операции[\s\S]*?12 USD/);
  assert.match(markup, /Текущая|охват|Охват/);
  assert.match(markup, /Серий в очереди: 2/);
});

test("drilldown retains both dates, currency, account and selected category", () => {
  const path = link("spend-operations", {...selection, category:"Music & media", mode:"expenses"});
  assert.equal(filters(path).start, selection.start);
  assert.equal(filters(path).end, selection.end);
  assert.equal(filters(path).currency, "USD");
  assert.equal(filters(path).account, "Card/Example");
  assert.equal(filters(path).category, "Music & media");
  assert.match(render({section:"spend"}, {selection, summary}, 2), /#spend\/operations\?[^" ]*category=Music\+%26\+media/);
});

test("an explicit all-accounts URL overrides an earlier single-account selection", () => {
  const path = link("spend", {...selection, account:""});
  assert.match(path, /[?&]account=/);
  assert.equal(filters(path, selection).account, "");
  assert.equal(filters(path, {start:"2026-11-07",end:"2026-11-07"}).start, selection.start);
});

test("refund detail keeps original and local categories and a known linked purchase", () => {
  const markup = operationDetails({id:2, merchant:"<shop>", account:"Card", kind:"refund", status:"Ок", currency:"RUB", cents:300,
    category:"Local", bankCategory:"Досуг", localCategory:"Local", refundOf:1, refundCandidates:[
      {id:1, posted:"2026-11-01", merchant:"Shop", currency:"RUB", cents:-1000},
    ]});
  assert.match(markup, /&lt;shop&gt;/);
  assert.match(markup, /Категория банка<\/dt><dd>Досуг/);
  assert.match(markup, /value="Local"/);
  assert.match(markup, /value="1" selected/);
});

test("filter caption escapes route values and daily bars link to that day",()=>{
  const page={section:"spend"};
  const bad=render(page,{summary,selection:{...selection,start:"<svg>" }},0);
  assert.doesNotMatch(bad,/<svg>/);
  const buckets=[{key:"2026-11-01",net:350},{key:"2026-11-02",net:500}];
  const chart=render(page,{summary:{...summary,estimated:null,net:850,buckets},selection},0);
  assert.match(chart,/class="day-bar"/);
  assert.match(chart,/start=2026-11-02&amp;end=2026-11-02/);
});
