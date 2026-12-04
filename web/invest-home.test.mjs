import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {test} from "node:test";
import {URL} from "node:url";
import vm from "node:vm";

const context = vm.createContext({});
vm.runInContext(readFileSync(new URL("./invest-home.js", import.meta.url), "utf8"), context);
vm.runInContext(readFileSync(new URL("./invest-home-tools.js", import.meta.url), "utf8"), context);
const {render} = context.financeInvestHome;
const {market, project, renderGoal, validateGoal} = context.financeInvestHomeTools;
const data = {
  today:"2026-12-05", through:"2026-12-04", futureThrough:"2027-11-30",
  months:[
    {month:"2025-11",coverage:"complete",totals:{dividend:{RUB:"80"}}},
    {month:"2026-10",coverage:"unconfirmed",totals:{}},
    {month:"2026-11",coverage:"complete",totals:{dividend:{RUB:"90",USD:"20"},coupon:{RUB:"11"}}},
  ],
  posted:[],
  upcoming:[{date:"2026-12-20",kind:"coupon",label:"TEST <demo>",rightsDate:"2026-12-18",
    amount:{value:"12.50",currency:"RUB"},snapshotEstimate:{value:"25.00",currency:"RUB"}}],
};

test("home payout charts distinguish covered zeros and unknown months per currency and account", () => {
  const html = render(data,"account&one",{currency:"RUB",kind:"dividend",period:"year"});
  assert.match(html,/Календарь выплат/);
  assert.match(html,/href="#invest\/payouts\/account%26one"/);
  assert.match(html,/90[^<]*₽/);
  assert.doesNotMatch(html,/20[^<]*\$/);
  assert.match(html,/Нет покрытия/);
  assert.match(html,/TEST &lt;demo&gt;/);
  assert.match(html,/Реестр ·/);
});

test("home payout unavailable state remains distinct from a completed empty period", () => {
  assert.match(render(null,null,{},"Нет связи"),/Нет связи/);
  assert.match(render({...data,months:[{month:"2026-11",coverage:"complete",totals:{}}],upcoming:[]},null,{}),/0[^<]*₽/);
});

test("goal models contributions at month end and respects scoped value", () => {
  const goal = validateGoal({type:"capital",target:"1500",contribution:"250",annual:"0"});
  assert.equal(project(1000,goal).reached,2);
  assert.equal(project(750,goal).reached,3);
  assert.equal(validateGoal({type:"income",target:"500",contribution:"0",annual:"0",yield:"0"}),null);
  const income = validateGoal({type:"income",target:"100",contribution:"0",annual:"0",yield:"10"});
  assert.equal(project(1000,income).reached,0);
  assert.match(renderGoal(goal,{value:"1000",currency:"RUB"}),/через 2 мес/);
});

test("quotes include only selected instruments and movers stay in their own currency", () => {
  const instrument = (key,label,amount) => ({key,label,price:amount,daily:amount});
  const rows = [instrument("a","FIRST <demo>",{value:"5",currency:"RUB"}),
    instrument("b","SECOND",{value:"86",currency:"USD"})];
  const result = market({quotes:rows,movers:rows},["b"],"RUB");
  assert.match(result,/FIRST &lt;demo&gt;/);
  assert.match(result,/\+5[^<]+₽/);
  assert.doesNotMatch(result,/\+86/);
});

test("percentage ranking compares only instruments with a shared period", () => {
  const price = {value:"5",currency:"RUB"};
  const result = market({movers:[],quotes:[
    {key:"a",label:"ONE",price,closeChange:"2",closeDay:"2026-12-04",previousCloseDay:"2026-12-03"},
    {key:"b",label:"TWO",price,closeChange:"45",closeDay:"2026-12-04",previousCloseDay:"2026-11-25"},
  ]},[],"RUB","close");
  assert.match(result,/2026-12-03 — 2026-12-04/);
  assert.match(result,/\+2%/);
  assert.doesNotMatch(result,/\+45%/);
});
