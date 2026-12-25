"use strict";

globalThis.financeDashboard = (() => {
  const escape = text => String(text ?? "").replace(/[&<>"']/g, c =>
    ({"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"}[c]));
  const number = new Intl.NumberFormat("ru-RU",{maximumFractionDigits:2});
  const signed = new Intl.NumberFormat("ru-RU",{maximumFractionDigits:2,signDisplay:"exceptZero"});
  const dates = new Intl.DateTimeFormat("ru-RU",{day:"numeric",month:"short",timeZone:"UTC"});
  const moscow = new Intl.DateTimeFormat("sv-SE",{timeZone:"Europe/Moscow",year:"numeric",month:"2-digit",day:"2-digit"});
  const short = date => dates.format(new Date(date));
  const finite = n => n != null && n !== "" && Number.isFinite(Number(n));
  function historyRange(now) {
    const day = Date.parse(moscow.format(now));
    const back = n => new Date(day - n * 86400000).toISOString().slice(0,10);
    return {from:back(91),to:back(1)};
  }

  // Calendar slots are deliberate. Missing dates must not shorten the period or join two lines.
  function samples(series, days) {
    if (!series?.to) return [];
    const map = new Map(series.points.map(p=>[p.date,p.value]));
    return Array.from({length:days},(_,k)=>{
      const date = new Date(Date.parse(series.to)-(days-1-k)*86400000).toISOString().slice(0,10);
      const raw = map.get(date);
      return {date,value:finite(raw)?Number(raw):null};
    });
  }

  function trend(rows, index) {
    const first=rows[0], last=rows[index];
    const period=short(first.date)+" — "+short(last.date);
    if (last.value===null || first.value===null) return "Нет оценки на границе периода · "+period;
    const diff=last.value-first.value;
    const percent=first.value>0 ? " · "+signed.format(diff/first.value*100)+"%" : "";
    return signed.format(diff)+" ₽"+percent+"　"+period;
  }

  function plot(rows) {
    const values=rows.flatMap(r=>r.value===null?[]:[r.value]);
    if (!values.length) return "";
    const min=Math.min(...values),max=Math.max(...values);
    const x=i=>600*i/(rows.length-1);
    const y=v=>max===min?85:155-(v-min)/(max-min)*140;
    const parts=[];
    rows.forEach(({value},i)=>{
      if(value===null)return;
      if(!i || rows[i-1].value===null)parts.push([]);
      parts.at(-1).push([x(i).toFixed(2),y(value).toFixed(2)]);
    });
    return `<div class="plot">
      <svg viewBox="0 0 600 170" preserveAspectRatio="none" aria-hidden="true">
        <defs><linearGradient id="wash" x2="0" y2="1"><stop stop-color="#bafa84" stop-opacity=".28"/>
        <stop offset="1" stop-color="#9feaa0" stop-opacity=".008"/></linearGradient></defs>
        ${[15,62,109,155].map(v=>`<path d="M0 ${v}H600" stroke="#ffffff28" stroke-dasharray="3 5"/>`).join("")}
        ${parts.map(points=>{
          const path="M"+points.join("L");
          return points.length===1?`<circle fill="#bbf995" cx="${points[0][0]}" cy="${points[0][1]}" r="3"/>`:
            `<path d="${path}V170H${points[0][0]}Z" fill="url(#wash)"/>
             <path d="${path}" vector-effect="non-scaling-stroke" fill="none" stroke="#bbf995" stroke-width="2.6" stroke-linejoin="round"/>`;
        }).join("")}
        <line id="guide" y1="0" y2="170" stroke="#ffffff77" stroke-dasharray="4 4"/>
        <circle id="handle" r="5" fill="#c4ffa0" stroke="#214734" stroke-width="2"/>
      </svg>
      <div class="bounds"><span>${number.format(max/1000)} тыс.</span><span>${number.format(min/1000)} тыс.</span></div>
      <input type="range" id="home-history" min="0" max="${rows.length-1}" value="${rows.length-1}" aria-label="Историческая стоимость по дням">
      </div><div class="axis">${[0,1/3,2/3,1].map(q=>`<span>${short(rows[Math.round(q*(rows.length-1))].date)}</span>`).join("")}</div>`;
  }

  function graph(data, days, total, title, unavailable) {
    if(unavailable)data=null;
    const rows=samples(data,days), chart=plot(rows);
    const warn=rows.some(r=>r.value===null);
    return `<section class="capital">
      <div class="capline"><a href="#invest/capital">Мой капитал ↗</a>
      <div class="periods" role="group" aria-label="Период истории">${[7,31,91].map((n,i)=>
        `<button id="home-days-${n}" data-days="${n}" aria-pressed="${n===days}">${["7 дн.","1 мес.","3 мес."][i]}</button>`).join("")}</div></div>
      <span class="valuation">${title}</span><strong class="balance">${total}</strong>
      ${chart?`<div class="change">${trend(rows,rows.length-1)}</div>${chart}
        <small>Изменение стоимости с учётом пополнений и выводов${warn?" · Есть пропуски":""}</small>`:
        `<div class="chart-empty">${unavailable || (data?.error?"История временно недоступна.":data?"В этот период нет подтверждённых оценок.":"Загружаем историю…")}
        <a href="#invest/analytics?tab=growth">Открыть динамику →</a></div>`}
    </section>`;
  }

  function bindHistory(root, data, days, selected) {
    const input=root.querySelector("#home-history");
    if(!input)return;
    const rows=samples(data,days), end=rows.length-1;
    const values=rows.filter(r=>r.value!==null).map(r=>r.value);
    const min=Math.min(...values), max=Math.max(...values);
    const balance=root.querySelector(".balance"), caption=root.querySelector(".valuation");
    const original=balance.textContent, title=caption.textContent;
    const guide=root.querySelector("#guide"), handle=root.querySelector("#handle");
    function show(index,active=true) {
      input.value=index;
      const row=rows[index], x=600*index/end;
      const display=row.value===null?"Нет оценки":number.format(row.value)+" ₽";
      guide.setAttribute("x1",x); guide.setAttribute("x2",x);
      guide.setAttribute("opacity",active?1:0);
      handle.setAttribute("cx",x);
      handle.setAttribute("cy",max===min?85:155-(row.value-min)/(max-min)*140);
      handle.setAttribute("opacity",row.value===null?0:1);
      input.setAttribute("aria-valuetext",short(row.date)+" · "+display);
      balance.textContent=active?display:original;
      caption.textContent=active?"На "+short(row.date):title;
      root.querySelector(".change").textContent=trend(rows,index);
    }
    const reset=()=>show(end,false);
    const move=e=>{
      const rect=input.getBoundingClientRect();
      show(Math.min(end,Math.max(0,Math.round(end*(e.clientX-rect.left)/rect.width))));
    };
    input.oninput=()=>show(+input.value);
    input.onpointermove=move;
    input.onpointerdown=e=>{input.focus({preventScroll:true});move(e);};
    input.onpointerleave=e=>{if(e.pointerType==="mouse")reset();};
    input.onblur=reset;
    input.onkeydown=e=>{if(e.key==="Escape")reset();};
    if(selected!=null)show(Math.min(end,+selected));else reset();
  }

  function forecasts(activity) {
    return (activity?.upcoming||[]).filter(e=>["dividend","coupon"].includes(e.kind) && e.status!=="canceled" && Number.isFinite(Date.parse(e.date)))
      .sort((a,b)=>a.date.localeCompare(b.date));
  }

  function payouts(activity, error, amount) {
    const events=forecasts(activity), totals=new Map();
    let incomplete=false;
    for(const event of events){
      const estimate=event.snapshotEstimate;
      if(event.status==="default" || !finite(estimate?.value) || !/^[A-Z]{3}$/.test(estimate.currency)){incomplete=true;continue;}
      totals.set(estimate.currency,(totals.get(estimate.currency)||0)+Number(estimate.value));
    }
    const coverage=activity?.issuerCoverage;
    const job=activity?.refresh?.state;
    const failed=job==="error" || job==="partial";
    const partial=coverage && coverage.checked<coverage.total;
    const status=error || (job==="loading"?"Обновляем календарь…":failed?"Не удалось обновить все объявления.":"");
    const empty=!activity ? (error?"":"Загружаем календарь…") :
      !coverage || partial || status ? "Данных для полного прогноза пока нет." : "Ближайших дивидендов и купонов нет.";
    const heading=activity?.futureThrough?"Прогноз до "+activity.futureThrough.split("-").reverse().join("."):"Прогноз по позициям";
    return `<section class="upcoming panel">
      <div class="between"><h2>Ближайшие выплаты</h2><a class="jump" href="#invest/payouts" aria-label="Все выплаты">→</a></div>
      <small>${escape(heading)}${incomplete||partial?" · часть сумм неизвестна":""}</small>
      <div class="sum">${[...totals].map(([currency,v])=>amount({value:String(v),currency})).join(" · ")}</div>
      ${status?`<p class="note" role="status">${escape(status)}${events.length?" Показаны сохранённые события.":""}</p>`:""}
      ${events.length?events.slice(0,3).map((e,k)=>`<button class="event" id="home-event-${k}" data-forecast="${k}">
        <span class="datebox"><b>${Number(e.date.slice(-2))}</b>${short(e.date).split(" ").at(-1).replace(".","")}</span>
        <span>${escape(e.label||e.instrument||"Выплата")}<small>${e.kind==="coupon"?"Купон":"Дивиденды"}${e.status==="default"?" · Дефолт":""}</small></span>
        <strong>${e.status==="default"?"—":amount(e.snapshotEstimate)}</strong><span aria-hidden="true">›</span></button>`).join(""):
        `<p class="empty">${empty}</p>`}
      ${coverage?`<small>Проверено инструментов · ${escape(coverage.checked)} из ${escape(coverage.total)}</small>`:""}
    </section>`;
  }

  function filterRows(input) {
    const journal=input.id!=="home-position-search";
    const panel=input.closest(".panel");
    const rows=panel.querySelectorAll(journal?".movement":"tbody tr");
    const query=input.value.trim().toLocaleLowerCase("ru");
    let count=0;
    for(const row of rows){
      const label=journal?row.firstElementChild:row.cells[0];
      const text=label.textContent+" "+(row.dataset.search||"");
      row.hidden=!text.toLocaleLowerCase("ru").includes(query);
      if(!row.hidden)count++;
    }
    if(journal){
      let visible=false;
      for(const item of [...panel.children].reverse()){
        if(item.matches(".movement") && !item.hidden)visible=true;
        if(item.matches("h3")){item.hidden=!visible;visible=false;}
      }
    }
    panel.querySelector("p.empty").hidden=count>0;
  }

  function rowDetails(button) {
    const fields=Array.from(button.closest("tr").cells,cell=>
      `<div><dt>${escape(cell.dataset.field)}</dt><dd>${escape(cell.innerText.trim())}</dd></div>`);
    return `<h2 id="dialog-title">${escape(button.innerText)}</h2><dl class="invest-facts">${fields.join("")}</dl>`;
  }

  function decorate(root, route, data, days, selected) {
    const title=document.getElementById("page-title");
    const heading=root.querySelector("h1");
    title.replaceChildren();
    if(heading) title.append(heading);
    else {
      const h=document.createElement("h1");
      h.textContent=route.journal?"Журнал операций":route.analytic==="payouts"?"Выплаты":
        route.section==="settings"?"Настройки":route.account?"Счёт":"Все портфели";
      title.append(h);
    }
    if(title.textContent==="Портфели")title.firstChild.textContent="Все портфели";
    for(const table of root.querySelectorAll("table")){
      const headers=Array.from(table.querySelectorAll("thead tr:last-child th"),th=>th.textContent.trim());
      if(!headers.length)continue;
      for(const row of table.querySelectorAll("tbody tr")){
        Array.from(row.cells).forEach((cell,k)=>{cell.dataset.field=headers[k]||"";});
      }
    }
    for(const bar of root.querySelectorAll("[data-height]"))bar.style.height=bar.dataset.height+"%";
    bindHistory(root,data,days,selected);
  }
  return {filterRows,rowDetails,historyRange,samples,trend,graph,forecasts,payouts,decorate};
})();
