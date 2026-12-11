import {test} from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import vm from "node:vm";
import {prepareCsv,clickCsv,periodSearches} from "./bank-page.js";

const bank = {origin:"https://www.tbank.ru",pathname:"/mybank/operations/",search:""};
function clock() {
  let ms = Date.now();
  return {Date:class extends Date {static now() { return ms; }},
    setTimeout:fn => { ms += 500; queueMicrotask(fn); }};
}
function el(text,click = () => {},attributes = {}) {
  return {innerText:text,click,getClientRects:()=>[{}],getAttribute:key=>attributes[key] ?? null};
}
function scenario({account="Счета и карты",signedIn=true,range="24 ноя − 30 ноя",start="2026-11-24",end="2026-11-30",
  initial="2026-11",displaySelection=true,disabled="",loadingReads=0,keyboardMenu=false,forwardDisabled=false,appliedSearch="",
  initialSearch="",initialLabel="Ноябрь",modernControls=false,productPressed=false,transferControls=[]}={}) {
  let open = false, share = false, sent = false, gridMonth=initial, transition=false;
  const location={...bank,search:initialSearch};
  const selected = [], monthsClicked=[];
  const period = el(initialLabel,()=>{open=true;});
  const accounts = el(account,undefined,modernControls
    ? {"aria-label":"Выбор счета и карты","aria-pressed":productPressed===null ? null : String(productPressed)}
    : {});
  const transfers=transferControls.map(value=>el("Без переводов",undefined,{"aria-pressed":String(value)}));
  const exportButton = modernControls
    ? el("",()=>{share=!keyboardMenu;},{"aria-label":"Экспорт операций"})
    : el("Открыть меню для экспорта операций",()=>{share=!keyboardMenu;});
  if(modernControls)period.getAttribute=key=>key==="aria-label"?"Фильтр периода: "+period.innerText:null;
  exportButton.dispatchEvent = event => { if (event.type==="keydown" && event.key==="Enter") share=true; };
  const menu = el("Скачать в CSV",()=>{sent=true;});
  const done = el("Готово",()=>{open=false;period.innerText=range;location.search=appliedSearch;});
  const offset = (day, n) => new Date(Date.parse(day+"T00:00:00Z") + n*86400000).toISOString().slice(0,10);
  function monthStep(n) {
    const d=new Date(gridMonth+"-15T00:00:00Z");
    d.setUTCMonth(d.getUTCMonth()+n);
    gridMonth=d.toISOString().slice(0,7); transition=true;
  }
  const arrows = [el("Назад",()=>monthStep(-1)),el("Вперёд",()=>monthStep(1),{"aria-disabled":String(forwardDisabled)})];
  const title = () => new Intl.DateTimeFormat("ru",{month:"long",timeZone:"UTC"})
    .format(new Date(gridMonth+"-01T00:00:00Z")) + " " + gridMonth.slice(0,4);
  const cells = () => {
    const grid=[];
    for(let i=-3;i<34;i++) {
      const date=offset(gridMonth+"-01",i);
      grid.push(el("",()=>{selected.push(date);monthsClicked.push(gridMonth);},{
        "data-date":date,"aria-selected":String(displaySelection && selected.includes(date)),
        "aria-disabled":String(disabled === date)
      }));
    }
    if (transition) { grid.push(...grid); transition=false; }
    return grid;
  };
  const calendar = {...el(""),get innerText(){return title();},querySelector:()=>true,querySelectorAll:selector=>{
    if(selector.includes("gridcell"))return cells();
    if(selector.includes("banner") || selector.includes("header"))return [el(title())];
    if(selector.includes("grid"))return [el("")];
    return [done,...arrows];
  }};
  const document = {hidden:true,querySelectorAll:selector=>{
    if (selector.includes("application")) return open ? [calendar] : [];
    if (selector.includes("menuitem")) return share ? [menu] : [];
    if (loadingReads-- > 0) return [exportButton];
    return signedIn ? [period,accounts,exportButton,...transfers,...open?[done]:[]] : [el("Войти")];
  }};
  const KeyboardEvent = class {constructor(type,init){Object.assign(this,init,{type});}};
  const ctx = vm.createContext({document,location,KeyboardEvent,getComputedStyle:()=>({visibility:"visible"}),...clock()});
  return {selected,monthsClicked,sent:()=>sent,opened:()=>share,
    run:()=>vm.runInContext("(" + prepareCsv.toString() + ")",ctx)(start,end,periodSearches(start,end))};
}

test("selects day and week separately and only opens an export with matching filters",async()=>{
  for (const data of [
    {start:"2026-11-30",end:"2026-11-30",range:"30 нояб"},
    {start:"2026-11-24",end:"2026-11-30",range:"24 − 30 нояб"}]) {
    const flow=scenario(data);
    assert.equal(await flow.run(),"ready");
    assert.deepEqual(flow.selected,[data.start,data.end]);
    assert.equal(flow.opened(),true);
    assert.equal(flow.sent(),false);
  }
});
test("requires all products and verified range, and leaves login alone",async()=>{
  for (const [opts,expect] of [[{account:"Карта"},"products"],[{signedIn:false},"login"],
    [{range:"1 ноя − 30 ноя"},"range_label"]]) {
    const flow=scenario(opts);
    assert.equal(await flow.run(),expect);
    assert.equal(flow.opened(),false);
  }
});
test("waits for the product chips and opens a keyboard-driven export menu",async()=>{
  const flow=scenario({loadingReads:12,keyboardMenu:true});
  assert.equal(await flow.run(),"ready");
});

test("uses both endpoints visible on the same settled bank calendar across a month boundary",async()=>{
  const flow=scenario({initial:"2026-12",start:"2026-11-25",end:"2026-12-01",range:"25 нояб − 1 дек",forwardDisabled:true});
  assert.equal(await flow.run(),"ready");
  assert.deepEqual(flow.monthsClicked,["2026-11","2026-11"]);
  assert.deepEqual(flow.selected,["2026-11-25","2026-12-01"]);
});
test("accepts the bank's exact Moscow range query and rejects additional product restrictions",async()=>{
  const query="?rangeStart=1795554000000&rangeEnd=1796158799999";
  for(const [appliedSearch,expected] of [[query,"ready"],[query+"&account=1","products"],[query.replace("5554","6554"),"products"]]){
    const flow=scenario({initial:"2026-12",start:"2026-11-25",end:"2026-12-01",range:"25 нояб − 1 дек",appliedSearch});
    assert.equal(await flow.run(),expected);
  }
});
test("opens the verified weekly deep link without driving the calendar",async()=>{
  const data={initialSearch:"?rangeStart=1795554000000&rangeEnd=1796158799999",initialLabel:"25 нояб − 1 дек",start:"2026-11-25",end:"2026-12-01"};
  const flow=scenario(data);
  assert.equal(await flow.run(),"ready");
  assert.deepEqual(flow.selected,[]);
  assert.equal(await scenario({...data,initialSearch:data.initialSearch+"&account=1"}).run(),"unavailable");
  assert.equal(await scenario({...data,initialLabel:"Декабрь"}).run(),"range_label");
});

test("handles the current export and filter labels while requiring the full verified range",async()=>{
  const start="2026-11-12",end="2026-12-11";
  const data={start,end,initialSearch:periodSearches(start,end)[1],initialLabel:"12 нояб\u00a0−\u00a011 дек",modernControls:true};
  const flow=scenario(data);
  assert.equal(await flow.run(),"ready");
  assert.deepEqual(flow.selected,[]);
  assert.equal(await scenario({...data,account:"Один продукт",productPressed:true}).run(),"products");
  assert.equal(await scenario({...data,productPressed:true}).run(),"products");
  assert.equal(await scenario({...data,productPressed:null}).run(),"products");
  assert.equal(await scenario({...data,transferControls:[false,true]}).run(),"products");
  assert.equal(await scenario({...data,initialLabel:"11 нояб − 11 дек"}).run(),"range_label");
});
test("moves the calendar when the endpoint is outside the displayed grid",async()=>{
  const flow=scenario({initial:"2026-12",start:"2026-12-31",end:"2027-01-12",range:"31 дек − 12 янв"});
  assert.equal(await flow.run(),"ready");
  assert.deepEqual(flow.monthsClicked,["2026-12","2027-01"]);
});
test("does not trust an unselected or disabled endpoint even with a matching label",async()=>{
  for(const opts of [{displaySelection:false},{disabled:"2026-11-30"}]) {
    const flow=scenario(opts);
    assert.equal(await flow.run(),opts.disabled ? "end_date" : "start_date");
    assert.equal(flow.opened(),false);
  }
});

test("tags the bank-generated CSV in its own tab and restores anchor methods",()=>{
  let cleanup;
  class Anchor {
    href="blob:https://www.tbank.ru/opaque";
    download="operations.csv";
    getAttribute(name) { return this[name] ?? null; }
    click() {}
    dispatchEvent() {}
  }
  const anchor=new Anchor();
  const click=Anchor.prototype.click;
  const item={...el("Скачать в CSV",()=>anchor.click()),closest:()=>null,querySelector:()=>null,contains:()=>false};
  const location={...bank,search:"?rangeStart=1795554000000&rangeEnd=1796158799999"};
  const allowed=periodSearches("2026-11-25","2026-12-01");
  const ctx=vm.createContext({HTMLAnchorElement:Anchor,location,
    document:{hidden:true,querySelectorAll:()=>[item],addEventListener(){},removeEventListener(){}},
    getComputedStyle:()=>({visibility:"visible"}),setTimeout:fn=>{cleanup=fn;}});
  const run=()=>vm.runInContext("("+clickCsv.toString()+")",ctx)("financehub-job-123.csv",allowed);
  assert.equal(run(),true);
  assert.equal(anchor.download,"financehub-job-123.csv");
  cleanup();
  assert.equal(Anchor.prototype.click,click);
  location.search += "&account=1";
  assert.equal(run(),false);
});

function pendingCsvClick({referencedLabel=false} = {}) {
  class Anchor {
    href = "blob:https://www.tbank.ru/download";
    getAttribute(name) { return this[name] ?? null; }
    click() {}
    dispatchEvent() {}
    contains() { return false; }
  }
  const listeners = {};
  const accessibleItem = referencedLabel ? el("",undefined,{"aria-labelledby":"csv-label"}) : el("Скачать в CSV");
  const item = {...accessibleItem,closest:()=>null,querySelector:()=>null,contains:()=>false};
  const document = {hidden:true,querySelectorAll:()=>[item],
    getElementById:id=>id==="csv-label" ? {textContent:"Скачать в CSV"} : null,
    addEventListener:(name,fn)=>{listeners[name]=fn;},
    removeEventListener:name=>{delete listeners[name];}};
  const ctx = vm.createContext({HTMLAnchorElement:Anchor,location:bank,document,
    getComputedStyle:()=>({visibility:"visible"}),setTimeout() {}});
  const run = vm.runInContext("("+clickCsv.toString()+")",ctx);
  assert.equal(run("financehub-job-123.csv",[""]),true);
  return {
    download(filename) {
      const anchor = new Anchor();
      anchor.download = filename;
      anchor.click();
      return anchor.download;
    },
    takeOver() {
      document.hidden = false;
      listeners.visibilitychange?.();
      document.hidden = true;
    }
  };
}

test("clicks an export action named by aria-labelledby",()=>{
  const page = pendingCsvClick({referencedLabel:true});
  assert.equal(page.download("operations.csv"),"financehub-job-123.csv");
});

test("only the first CSV generated after the menu click receives the job name",()=>{
  const page = pendingCsvClick();
  assert.equal(page.download("statement.pdf"),"statement.pdf");
  assert.equal(page.download("operations.csv"),"financehub-job-123.csv");
  assert.equal(page.download("later.csv"),"later.csv");
});

test("taking over the pending export tab cancels filename interception",()=>{
  const page = pendingCsvClick();
  page.takeOver();
  assert.equal(page.download("other.csv"),"other.csv");
});

function worker(durable={}, downloads=[]) {
  const listeners={},state={},closed=[],requests=[],jobs=[];
  let now = Date.now();
  const event = name => ({addListener:f=>{listeners[name]=f;}});
  const storage = store => ({
    async get(keys) {return structuredClone(Object.fromEntries([keys].flat().map(k=>[k,store[k]])));},
    async set(newState) {Object.assign(store,structuredClone(newState));},
    async remove(keys) {for(const k of [keys].flat())delete store[k];}
  });
  let fetchStatus=200;
  const chrome={storage:{session:storage(state),local:storage(durable)},downloads:{onDeterminingFilename:event("name"),
    search:async ({id})=>downloads.filter(item=>item.id===id)},
    tabs:{onActivated:event("active"),get:async()=>({active:false,url:undefined}),remove:async id=>closed.push(id)},
    alarms:{onAlarm:event("alarm")},runtime:{onStartup:event("startup"),onInstalled:event("installed")}};
  const ctx=vm.createContext({chrome,AbortSignal,periodSearches,prepareCsv,clickCsv,
    Date:class extends Date {static now() { return now; }},
    setTimeout:(fn,ms)=>{now+=ms;queueMicrotask(fn);},
    fetch:async(url,options)=>{
    requests.push({action:url.split("/").at(-1),body:JSON.parse(options.body)});
    return {ok:fetchStatus===200,status:fetchStatus,json:async()=>jobs.shift() || {}};
  }});
  const code=readFileSync(new URL("./worker.js",import.meta.url),"utf8").replace(/^import .*\r?\n/,"").replace(/^void enable\(\);$/m,"");
  vm.runInContext(code,ctx);
  return {state,durable,closed,requests,listeners,jobs,chrome,advance:ms=>{now+=ms;},
    call:name=>vm.runInContext(name,ctx),status:n=>{fetchStatus=n;}};
}

test("a slow named download completes on a later alarm and an abandoned one expires",async()=>{
  for (const abandoned of [false,true]) {
    const download = {id:42,state:"in_progress",filename:"C:/Downloads/FinanceHub/123.csv",exists:true};
    const w = worker({},[download]);
    w.jobs.push({id:"123",start:"2026-11-25",end:"2026-12-01"});
    let tab;
    w.chrome.tabs.create = async ({url})=>(tab={id:5,active:false,url,status:"complete"});
    w.chrome.tabs.get = async ()=>tab;
    w.chrome.scripting = {executeScript:async ({world})=>{
      if (!world) return [{result:"ready"}];
      await new Promise(resolve=>w.listeners.name({
        id:42,url:"blob:https://www.tbank.ru/opaque",filename:"financehub-job-123.csv"
      },resolve));
      return [{result:true}];
    }};
    await w.call("poll")();
    assert.deepEqual(w.requests.map(request=>request.action),["job"]);
    w.advance(3*60000);
    await w.call("poll")();
    assert.equal(w.requests.length,1);
    if (abandoned) w.advance(60*60000);
    else download.state = "complete";
    await w.call("poll")();
    assert.equal(w.requests.at(-1).body.status,abandoned ? "error" : "downloaded");
  }
});

test("a correlated download survives Chrome restart and delayed receipt delivery",async()=>{
  const downloads = [{id:42,state:"complete",filename:"C:/Downloads/FinanceHub/123.csv",exists:true}];
  const first = worker();
  first.state.job = {id:"123",tabId:5,created:Date.now()};
  await new Promise(resolve=>first.listeners.name({
    id:42,url:"blob:https://www.tbank.ru/opaque",filename:"financehub-job-123.csv"
  },resolve));
  const restarted = worker(first.durable,downloads);
  restarted.status(503);
  await restarted.call("poll")();
  const receipt = {action:"result",body:{id:"123",status:"downloaded",filename:"123.csv"}};
  assert.deepEqual(restarted.requests,[receipt]);
  assert.deepEqual(restarted.closed,[]);
  const next = worker(first.durable);
  await next.call("poll")();
  assert.deepEqual(next.requests,[receipt]);
  assert.deepEqual(next.closed,[]);
  await next.call("poll")();
  assert.equal(next.requests.at(-1).action,"job");
});
test("declines unrelated downloads, accepts only the specific job's bank download",async()=>{
  const w=worker();
  w.state.job={id:"123",tabId:5,created:Date.now()};
  const item={id:42,url:"blob:https://www.tbank.ru/opaque",filename:"financehub-job-123.csv"};
  assert.equal(w.listeners.name({...item,filename:"operations.csv"},()=>assert.fail()),undefined);
  assert.equal(w.listeners.name({...item,url:"https://example.org/f.csv"},()=>assert.fail()),undefined);
  await new Promise(resolve=>w.listeners.name(item,suggestion=>{
    assert.equal(suggestion.filename,"FinanceHub/123.csv");resolve();}));
  const duplicate = await new Promise(resolve=>w.listeners.name({...item,id:43},resolve));
  assert.equal(duplicate,undefined);
});
test("terminal stale lease does not block future jobs; server downtime retains outbox",async()=>{
  const w=worker();
  w.durable.outbox={id:"123",status:"login"};
  w.status(503);
  await w.call("deliver")(w.durable.outbox);
  assert.ok(w.durable.outbox);
  w.status(400);
  await w.call("deliver")(w.durable.outbox);
  assert.equal(w.durable.outbox,undefined);
});

test("the tunnel bridge retries its saved upload when the desktop helper is offline",async()=>{
  const w = worker({outbox:{id:"123",status:"downloaded",upload:true,filename:"123.csv"}});
  w.status(503);
  await w.call("poll")();
  assert.equal(w.requests[0].action,"upload");
  assert.ok(w.durable.outbox);
  w.status(200);
  await w.call("poll")();
  assert.equal(w.durable.outbox,undefined);
});
test("closes unattended redirected tab but preserves a tab taken over by user",async()=>{
  const w=worker();
  w.state.job={id:"123",tabId:5};
  await w.call("closeJobTab")(w.state.job);
  assert.deepEqual(w.closed,[5]);
  await w.listeners.active({tabId:5});
  await w.call("closeJobTab")(w.state.job);
  assert.deepEqual(w.closed,[5]);
});
