import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {test} from "node:test";
import {URL, URLSearchParams} from "node:url";
import vm from "node:vm";

const context = vm.createContext({URLSearchParams});
vm.runInContext(readFileSync(new URL("./invest-analysis.js", import.meta.url), "utf8"), context);
vm.runInContext(readFileSync(new URL("./invest-chart-details.js", import.meta.url), "utf8"), context);
const {render,routeSettings,link,draw}=context.financeInvestAnalysis;
const range={from:"2026-02-01",to:"2026-05-01"};
const points=[{date:"2026-02-01",value:"9000",positions:{share:"700"}},
  {date:"2026-02-02",value:"9500",positions:{share:"800"}}];
const data={holdings:{complete:true,positions:[{key:"share",kind:"share",label:"Демо",value:"800",cost:"700"}],weights:[],cash:[]},
  series:{points}, growth:{profit:[],monthly:[]},instruments:{share:"Демо"},activity:{months:[]},
  payouts:{postedCoverage:"complete",posted:[]},returns:{profit:"25",xirr:{value:"4"},twr:{value:null}}};
const state=(tab,analytics=data)=>({analytics,route:{account:"sample&one"},analysisFilters:{tab,...range}});

test("six analytics routes preserve account and filter context",()=>{
  const hash=link("sample&one",{tab:"growth",asset:"hold & check",rate:"7.5",...range});
  assert.match(hash,/^#invest\/analytics\/sample%26one\?/);
  const read=routeSettings(hash,range);
  assert.equal(read.asset,"hold & check");
  assert.equal(read.rate,"7.5");
  assert.equal(read.tab,"growth");
  assert.equal(routeSettings("#invest/analytics?tab=report",range).tab,"general");
  assert.equal((render(state("general")).match(/#invest\/analytics\/sample%26one\?/g)||[]).length,6);
});

test("the saved preference controls disclosed exclusions across analytics tabs",()=>{
  const unpriced={...data,returns:{...data.returns,profit:null,xirr:{value:null}},
    instruments:{share:"Демо",receipt:"Расписка"},
    holdings:{...data.holdings,positions:[...data.holdings.positions,{key:"receipt",label:"Демо-расписка",units:"10"}]},
    returnsWithoutPositions:{positions:[
      {instrument:"receipt",name:"Демо-расписка",ticker:"DEMO",isin:"TEST123",missingDates:["2026-01-31"]},
      {instrument:"other",ticker:"OTHER",missingDates:["2026-05-01"]},
    ],profit:"-12.34",xirr:{value:"-0.00635"}}};
  const defaultState=state("general",unpriced);
  const hash=link(defaultState.route.account,{...defaultState.analysisFilters,without:"receipt"});
  assert.doesNotMatch(hash,/without/);
  assert.doesNotMatch(render({...defaultState,analysisFilters:routeSettings(hash+"&without=receipt",range)}),/Без 2 позиций/);
  const active={...defaultState,homePrefs:{excludeUnpricedReturns:true}};
  const html=render(active);
  assert.match(html,/Прибыль за период · без 2 позиций/);
  assert.match(html,/-12,34\s₽/);
  assert.match(html,/-0,00635\s%/);
  assert.match(html,/Демо-расписка/);
  assert.match(html,/Какие бумаги исключены/);
  assert.match(html,/DEMO · TEST123/);
  assert.match(html,/31\.01\.2026/);
  assert.match(html,/OTHER/);
  assert.match(render({...active,analysisFilters:{...active.analysisFilters,tab:"metrics"}}),/XIRR · без 2 позиций/);
  assert.doesNotMatch(render({...active,analysisFilters:{...active.analysisFilters,asset:"share"}}),/Какие бумаги исключены/);
  const blocked={...unpriced,returnsWithoutPositions:{...unpriced.returnsWithoutPositions,
    profit:null,reason:"unpriced_position_activity"}};
  const unavailable=render({...active,analytics:blocked});
  assert.match(unavailable,/У каких бумаг нет котировок/);
  assert.doesNotMatch(unavailable,/Какие бумаги исключены|-12,34/);
});

test("monthly unknown payouts stay unknown while a covered month can be zero",()=>{
  const html=render(state("income",{...data,activity:{months:[
    {month:"2026-02",coverage:"complete",totals:{},unknownKinds:["coupon"]},
    {month:"2026-03",coverage:"complete",totals:{},unknownKinds:[]},
  ]}}));
  assert.match(html,/<tr><th scope="row">февраль<\/th><td>—<\/td>/);
  assert.match(html,/<tr><th scope="row">март<\/th><td>0,00\s₽<\/td>/);
});

test("asset chart uses only that asset's plotted values and excludes benchmarks",()=>{
  const selected={...state("growth"),analysisFilters:{tab:"growth",asset:"share",...range}};
  const html=render(selected);
  assert.match(html,/Стоимость выбранного актива/);
  assert.doesNotMatch(html,/IMOEX/);
  const slider={value:1,setAttribute(){},addEventListener(){}};
  const output={};
  const context=new Proxy({},{get:()=>()=>{},set:()=>true});
  const canvas={width:1080,height:268,dataset:{analysisLine:"price"},addEventListener(){},getContext:()=>context,
    parentElement:{querySelector:key=>key==="input"?slider:output}};
  draw({querySelectorAll:key=>key==="[data-analysis-line]"?[canvas]:[]},data,{},selected.analysisFilters);
  assert.match(output.textContent,/Демо 800,00\s₽/);
  assert.doesNotMatch(output.textContent,/9\s500|Портфель/);
});

test("a foreign instrument never becomes a selectable option in a scoped portfolio",()=>{
  const show=tab=>render({...state(tab),analysisFilters:{tab,asset:"foreigner",...range}});
  assert.doesNotMatch(show("general"),/value="foreigner"/);
  assert.match(show("general"),/Инструмент недоступен в этой выборке/);
  assert.doesNotMatch(show("metrics"),/id="lab-asset"/);
  assert.doesNotMatch(show("bonds"),/id="lab-asset"/);
  assert.doesNotMatch(show("general"),/id="lab-from"/);
  assert.match(render({...state("general"),analysisFilters:{tab:"general",preset:"custom",...range}}),/id="lab-from"/);
});

test("donut details follow the hovered sector, while the hole has no data",()=>{
  const ring={dataset:{investRing:JSON.stringify([[50,"Акции"],[100,"Фонды"]])},
    getBoundingClientRect:()=>({left:0,top:0,width:100,height:100})};
  const detail=context.financeInvestChartDetails.segment;
  assert.equal(detail(ring,{clientX:95,clientY:50}),"Акции");
  assert.equal(detail(ring,{clientX:7,clientY:50}),"Фонды");
  assert.equal(detail(ring,{clientX:50,clientY:50}),"");
});

test("mobile selector follows active analytics tab and shows one selected chart",()=>{
  const profit={...state("growth",{...data,growth:{profit:points,monthly:[]}}),analysisOptions:{growthChart:"profit"}};
  const html=render(profit);
  assert.match(html,/id="lab-section"[^>]*>[\s\S]*?value="growth" selected/);
  assert.match(html,/data-analysis-line="profit"/);
  assert.doesNotMatch(html,/data-analysis-line="price"/);
  assert.equal(render(state("diversity")).match(/data-lab-ring=/g).length,1);
  assert.match(render({...state("diversity"),analysisOptions:{dimension:"instrument"}}),/известные позиции/);
});
