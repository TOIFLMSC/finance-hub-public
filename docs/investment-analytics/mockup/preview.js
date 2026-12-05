"use strict";

const tabs = {general:"Общее", diversity:"Диверсификация", income:"Дивиденды", growth:"Рост", metrics:"Метрики", bonds:"Облигации"};
const demo = [
  {name:"Север Энерго", type:"Акции", group:"Промышленность", scope:"broker", value:134000, cost:119000, received:4200, announced:5500},
  {name:"Городские облигации 04", type:"Облигации", group:"Муниципальный долг", scope:"broker", value:82000, cost:85000, received:3100, announced:6800, maturity:2029},
  {name:"Фонд ликвидности", type:"Фонды", group:"Денежный рынок", scope:"iis", value:114000, cost:100000, received:0, announced:0},
  {name:"Казначейский выпуск 08", type:"Облигации", group:"Государственный долг", scope:"iis", value:96000, cost:88000, received:3900, announced:7100, maturity:2034},
];
const rub = new Intl.NumberFormat("ru-RU",{style:"currency",currency:"RUB",maximumFractionDigits:0});
const params = document.getElementById("selection");
const outlet = document.getElementById("content");
const opts = {search:"", sort:"value", mode:"value", dimensions:"type", basis:"value", reference:"both", bondBy:"date"};
const chartSeries={portfolio:[[0,0,0,0],"#255b46","Портфель"],imoex:[[0,.014,-.014,-.038],"#9f5b25","IMOEX"],
  mcftr:[[0,.017,.022,.024],"#527b84","MCFTR"]};
const value = v => v == null ? "—" : rub.format(v);
const sum = (rows,key) => rows.reduce((a,row)=>a+row[key],0);
const metrics = pairs => `<div class="metrics">${pairs.map(([label,number])=>`<p class="metric"><span>${label}</span><strong>${number}</strong></p>`).join("")}</div>`;
const table = (head,rows) => `<div class="scroll" role="region" aria-label="Таблица значений" tabindex="0"><table><thead><tr>
  ${head.map(entry=>`<th scope="col">${entry}</th>`).join("")}</tr></thead><tbody>${rows.map(([label,...values])=>
  `<tr><th scope="row">${label}</th>${values.map(v=>`<td>${v}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
const bars = entries => {
  const max = Math.max(1,...entries.map(([,v])=>v || 0));
  return `<div class="bars">${entries.map(([label,v])=>`<div class="bar-row"><span>${label}</span>${v==null?'<small>Нет покрытия</small>':`<meter aria-label="${label}" max="${max}" value="${v}"></meter>`}<strong>${value(v)}</strong></div>`).join("")}</div>`;
};
const section = (title,content) => `<section><h2>${title}</h2>${content}</section>`;
const safe = value => String(value).replace(/[<>&"]/g,c=>({"<":"&lt;",">":"&gt;","&":"&amp;",'"':"&quot;"})[c]);
const select = (key,label,values) => `<label>${label}<select data-preview="${key}">${Object.entries(values).map(([id,t])=>
  `<option value="${id}"${id===opts[key]?" selected":""}>${t}</option>`).join("")}</select></label>`;
const toolbar = content => `<div class="filters">${content}</div>`;

function link(tab, selection) {
  return "#" + tab + "?" + new URLSearchParams(selection);
}
function restore() {
  const [tab, search] = location.hash.slice(1).split("?");
  if(search){
    const values = new URLSearchParams(search);
    for (const field of params.elements) {
      const chosen = values.get(field.name);
      if ([...field.options].some(option=>option.value===chosen)) field.value=chosen;
    }
  }
  return Object.hasOwn(tabs,tab) ? tab : "general";
}

function present() {
  const tab = restore();
  const selection = Object.fromEntries(new FormData(params));
  document.getElementById("tabs").innerHTML = Object.entries(tabs).map(([id,label])=>
    `<a href="${safe(link(id,selection))}"${id===tab?' aria-current="page"':""}>${label}</a>`).join("");
  const {scope,period,coverage} = selection;
  let rows = demo.filter(row=>scope==="all"||row.scope===scope);
  const partial = coverage==="partial";
  if(coverage==="empty") rows=[];
  if(!rows.length){outlet.innerHTML=section(tabs[tab],'<p>В портфеле нет позиций. Стоимость 0 ₽.</p>');return;}
  const amount=sum(rows,"value"), cost=sum(rows,"cost");
  const summary=partial?'<p class="muted" role="status">Часть истории недоступна. Показанные значения оценки имеют подтверждённый источник.</p>':"";
  const opening=amount*(period==="2"?.94:.88);
  const returns=partial?"—":new Intl.NumberFormat("ru-RU",{style:"percent",maximumFractionDigits:2}).format(amount/opening-1);
  const monthly=["Август","Сентябрь","Октябрь","Ноябрь"];
  const selectedMonths=monthly.map((name,idx)=>[name,idx]).slice(-Number(period));
  const lastMonths=selectedMonths.map(([label,idx])=>[label,partial&&idx===2?null:
    rows.reduce((total,row)=>total+(Math.floor(row.received/4)+(idx===3?row.received%4:0)),0)]);
  const received=lastMonths.reduce((total,[,n])=>total+(n??0),0);
  const lastSamples=selectedMonths.map(([label,idx])=>[label,partial&&idx===2?null:Math.round(amount*(.91+idx*.03))]);
  const lines=opts.reference==="none"?[chartSeries.portfolio]:Object.values(chartSeries);
  const chartRows=lastSamples.map(([label,v],idx)=>[label,lines.map(([changes])=>v==null?null:v+amount*changes[idx])]);
  const bonds=rows.filter(row=>row.maturity).sort((a,b)=>opts.bondBy==="date"?a.maturity-b.maturity:a.group.localeCompare(b.group));
  const horizon=Math.max(1,...bonds.map(row=>row.maturity-2026));
  const views={
    general:()=>metrics([["Текущая стоимость",value(amount)],["Себестоимость позиций",value(cost)],["Динамика стоимости",returns]])+
      section("Текущие позиции",toolbar(`<label>Поиск<input data-preview="search" value="${safe(opts.search)}"></label>`+
        select("sort","Порядок",{value:"По стоимости",name:"По названию"})+select("mode","Поля",{value:"Стоимость",received:"Выплаты"}))+
        table(["Актив",opts.mode==="value"?"Стоимость":"Зачислено за период","Вложено"],
          rows.filter(row=>row.name.toLowerCase().includes(opts.search.toLowerCase()))
            .sort((a,b)=>opts.sort==="value"?b.value-a.value:a.name.localeCompare(b.name,"ru")).map(row=>
            [row.name,value(opts.mode==="value"?row.value:partial?null:Math.floor(row.received/4)*Number(period)+row.received%4),value(row.cost)]))),
    diversity:()=>section("Разрез по активам",bars(rows.map(row=>[row.name,row[opts.basis]])))+
      section("Структура",toolbar(select("dimensions","Разрез",{type:"Классы",group:"Секторы"})+select("basis","База",{value:"Стоимость",cost:"Вложения"}))+
        table(["Группа","Сумма","Доля"],[...new Set(rows.map(row=>row[opts.dimensions]))].map(type=>{
        const part=sum(rows.filter(row=>row[opts.dimensions]===type),opts.basis);
        return [type,value(part),Math.round(part/sum(rows,opts.basis)*100)+"%"];
      }))),
    income:()=>metrics([[partial?"Известные зачисления":"Получено",value(received)],["Объявлено",value(sum(rows,"announced"))],["Рейтинг","Нет источника"]])+
      `<div class="split">${section("Полученные выплаты",bars(lastMonths))}${section("Объявленные выплаты по бумагам",bars(rows.map(row=>[row.name,row.announced])))}</div>`,
    growth:()=>section("Стоимость портфеля",toolbar(select("reference","Бенчмарки",{both:"IMOEX и MCFTR",none:"Только портфель"}))+`<figure><canvas id="chart" width="960" height="230" aria-label="Изменение стоимости по месяцам"></canvas>
      <figcaption>${lines.map(([,color,label])=>`<span class="chart-legend" style="--series:${color}">${label}</span>`).join("")}<p>Стоимость на закрытие. Пропуски отмечают даты без оценки.</p></figcaption></figure>
      <details class="chart-data"><summary>Значения по месяцам</summary>${table(["Месяц",...lines.map(([, ,label])=>label)],chartRows.map(([k,values])=>[k,...values.map(value)]))}</details>`)+
      section("Результат текущих позиций",table(["Актив","Разница к себестоимости"],rows.map(row=>[row.name,value(row.value-row.cost)]))),
    metrics:()=>metrics([["Динамика стоимости",returns],["TWR","—"],["P/E акций",rows.some(row=>row.type==="Акции")?"8,2×":"Нет акций"]])+
      section("Риск",table(["Метрика","Значение","Условие"],["Волатильность","Бета","Шарп","Сортино"].map(label=>[label,"—","В примере четыре точки закрытия"]))),
    bonds:()=>section("Шкала погашений",toolbar(select("bondBy","Порядок",{date:"По сроку",type:"По типу"}))+
      table(["Выпуск",`Шкала, 2026–${2026+horizon}`,"Оферта","Погашение"],bonds.map(row=>
        [row.name,`<div class="term" aria-hidden="true"><meter aria-hidden="true" value="${row.maturity-2026}" max="${horizon}"></meter>${row.maturity===2029?`<span style="left:${100*2/horizon}%"></span>`:""}</div>`,row.maturity===2029?"05.11.2028":"Нет данных",`18.06.${row.maturity}`])))+
      section("Денежные потоки облигаций",table(["Бумага","Год погашения","Объявленные купоны"],rows.filter(row=>row.maturity).map(row=>[row.name,row.maturity,value(row.announced)]))),
  };
  outlet.innerHTML=summary+views[tab]();
  if(tab==="growth") draw(chartRows,amount,lines);
}

function draw(rows,amount,lines) {
  const ctx=document.getElementById("chart").getContext("2d");
  for(const y of [25,70,115,160,205]){ctx.fillStyle="#d1d9cc";ctx.fillRect(0,y,960,1);}
  for(const [index,[,color]] of lines.entries()){
    ctx.beginPath();
    ctx.lineWidth=3;
    ctx.strokeStyle=color;
    let started=false;
    rows.forEach(([,values],idx)=>{
      const v=values[index];
      if(v===null){started=false;return;}
      const x=25+910*idx/Math.max(1,rows.length-1), y=210-(v/amount-.8)*730;
      if(started)ctx.lineTo(x,y);else {ctx.moveTo(x,y);ctx.lineTo(x+1,y);}
      started=true;
    });
    ctx.stroke();
  }
}

params.addEventListener("change",()=>{location.hash=link(location.hash.slice(1).split("?")[0]||"general",Object.fromEntries(new FormData(params)));});
outlet.addEventListener("change",event=>{
  const key=event.target.dataset.preview;
  if(key){opts[key]=event.target.value;present();outlet.querySelector(`[data-preview="${key}"]`)?.focus();}
});
window.addEventListener("hashchange",event=>{
  const tabOf=url=>new URL(url).hash.slice(1).split("?")[0]||"general";
  present();
  if(tabOf(event.oldURL)!==tabOf(event.newURL))document.querySelector('[aria-current="page"]').focus();
});
present();
