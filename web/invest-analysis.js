"use strict";

globalThis.financeInvestAnalysis = (() => {
  const tabs = {general:"Общее", diversity:"Диверсификация", income:"Дивиденды", growth:"Рост", metrics:"Метрики", bonds:"Облигации"};
  const kinds = {share:"Акции",etf:"Фонды",bond:"Облигации",cash:"Валюта",futures:"Фьючерсы",option:"Опционы"};
  const sections = {instrument:"Активы",kind:"Классы",sector:"Секторы",currency:"Валюты котировки",country:"Страны риска",region:"Регионы"};
  const money = new Intl.NumberFormat("ru-RU",{style:"currency",currency:"RUB",maximumFractionDigits:2});
  const decimal = new Intl.NumberFormat("ru-RU",{maximumFractionDigits:2});
  const time = new Intl.DateTimeFormat("ru-RU",{dateStyle:"medium",timeStyle:"short",timeZone:"Europe/Moscow"});
  const escape = value => String(value ?? "").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
  const fmt = (value,unit="") => value == null ? "—" : unit==="₽" ? money.format(Number(value)) : decimal.format(Number(value))+(unit?" "+unit:"");
  const knownSum = numbers => numbers.length && numbers.every(n=>n!=null) ? numbers.reduce((sum,n)=>sum+Number(n),0) : null;
  const options = {generalMode:"positions",sort:"value",dimension:"kind",basis:"value",payout:"regular",currency:"RUB",
    incomeMode:"amount",groupIncome:"asset",benchmark:"both",growthUnit:"percent",bondGroup:"type",showSold:false,search:""};
  const hide = text=>`<p class="empty">${escape(text)}</p>`;
  const known = value=>value===null?"Нет подтверждённых данных":"";
  const heading = (label,content)=>`<section class="panel lab-section"><h2>${escape(label)}</h2>${content}</section>`;
  const aside = content=>`<p class="note lab-note">${escape(content)}</p>`;
  const formDate = v => /^\d{4}-\d\d-\d\d$/.test(v || "") ? v : null;
  const signed = (value,unit) => value > 0 ? "+"+fmt(value,unit) : fmt(value,unit);
  const valueCell = (value,unit,showSign=true) => `<span class="${value<0?"lab-negative":""}">${showSign?signed(value,unit):fmt(value,unit)}</span>`;
  const regularAnnouncement = row => row.kind==="coupon" || row.kind==="dividend"&&row.regular===true;

  function routeSettings(hash, defaults) {
    const params = new URLSearchParams(hash.split("?")[1] || "");
    const tab = params.get("tab") || "";
    const rate = params.get("rate") || "";
    return {tab:Object.hasOwn(tabs,tab)?tab:"general", from:formDate(params.get("from"))||defaults.from,
      to:formDate(params.get("to"))||defaults.to, asset:params.get("asset")||"",preset:params.get("preset")||"",
      rate:/^-?\d{1,3}(\.\d{1,4})?$/.test(rate)&&Number(rate)>-100&&Number(rate)<=100?rate:""};
  }
  function link(account, filters) {
    const path = "#invest/analytics"+(account?"/"+encodeURIComponent(account):"");
    const query = new URLSearchParams();
    for (const key of ["tab","from","to","asset","rate","preset"]) {
      if (filters[key] && !(key==="tab" && filters[key]==="general")) query.set(key,filters[key]);
    }
    return path+(query.size?"?"+query:"");
  }
  const select = (key,label,entries,selected,scope="data-lab") => `<label>${escape(label)}<select id="lab-${key}" ${scope}="${key}" name="${key}">
    ${Object.entries(entries).map(([code,text])=>`<option value="${escape(code)}"${code===selected?" selected":""}>${escape(text)}</option>`).join("")}</select></label>`;
  const toolbar = contents=>`<div class="lab-tools">${contents}</div>`;
  const table = (headers,rows,label="Значения",sort) => rows.length ? `<div class="lab-scroll" role="region" aria-label="${escape(label)}" tabindex="0"><table><thead><tr>
    ${headers.map(([key,title,detail])=>`<th scope="col"${key===sort?' aria-sort="descending"':""}>${escape(title)}${detail||""}</th>`).join("")}</tr></thead><tbody>
    ${rows.map(([name,...values])=>`<tr><th scope="row">${name}</th>${values.map(value=>`<td>${value}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`:
    hide("В этой выборке нет строк.");
  const kpis = pairs=>`<dl class="lab-kpis">${pairs.map(([title,value,detail])=>`<div><dt>${escape(title)}</dt><dd>${value}</dd>${detail?`<small>${escape(detail)}</small>`:""}</div>`).join("")}</dl>`;
  const name = row => `<span>${escape(row.label || row.ticker || row.key)}</span>${row.ticker && row.ticker!==row.label?`<small> ${escape(row.ticker)}</small>`:""}`;

  function observedPaid(data, filters, settings) {
    const allowed = settings.payout==="regular"?["dividend","coupon"]:[settings.payout];
    return (data.payouts?.posted||[]).filter(row=>row.date>=filters.from && row.date<=filters.to && allowed.includes(row.kind)
      && (row.amount?.currency===settings.currency || !row.amount) && (!filters.asset || row.instrument===filters.asset));
  }
  const quantities = rows => {
    const list = new Map();
    for (const [key,value] of rows) {
      const current = list.get(key)||{total:0,known:0,unknown:0};
      if (value==null) current.unknown++;
      else {current.total+=Number(value);current.known++;}
      list.set(key,current);
    }
    return list;
  };
  const bucketValue = entry=>entry?.known ? entry.total : null;

  function bars(rows,unit) {
    if(!rows.length) return hide("Нет подтверждённых наблюдений для этого разреза.");
    const max = Math.max(1,...rows.map(([,n])=>Math.abs(n||0)));
    return `<ol class="lab-bars">${rows.map(([label,n])=>`<li tabindex="0" data-invest-tip="${escape(label+" · "+(n==null?known(n):fmt(n,unit)))}"><span>${escape(label)}</span>
      ${n==null?`<small>${known(n)}</small>`:`<meter min="0" max="${max}" value="${Math.abs(n)}" aria-label="${escape(label)}"></meter>`}
      <strong>${valueCell(n,unit)}</strong></li>`).join("")}</ol>`;
  }

  function yearBars(years,months,unit) {
    const ceiling=Math.max(1,...months.flatMap(([,values])=>values.map(value=>Math.abs(value??0))));
    return `<div class="lab-years" aria-hidden="true">${months.map(([label,values])=>`<div class="lab-month">
      <div>${values.map((value,i)=>value==null?'<span class="lab-month-gap"></span>':
        `<span class="lab-month-bar lab-month-year-${i}" data-lab-offset="${Math.abs(value)/ceiling*100}"
          data-invest-tip="${escape(`${label} ${years[i]} · ${fmt(value,unit)}`)}"></span>`).join("")}</div>
      <small>${label.slice(0,3)}.</small></div>`).join("")}</div><div class="lab-years-legend" aria-hidden="true">${years.map((year,i)=>
      `<span class="lab-month-year-${i}">${year}</span>`).join("")}</div>` +
      `<details><summary>Значения по месяцам</summary>${table([["month","Месяц"],...years.map(year=>[year,year])],
        months.map(([label,values])=>[label,...values.map(value=>fmt(value,unit))]),"Полученные суммы по месяцам и годам")}</details>`;
  }

  function general(data, accounts, filters, s) {
    const snapshot=data.holdings;
    const partial = filters.returnCoverage?.profit != null ? filters.returnCoverage : null;
    const returns = partial || data.returns;
    const returnLabel = partial ? exclusionLabel(partial) : "";
    const live = snapshot.positions.filter(row=>!filters.asset || row.key===filters.asset);
    const realized = quantities((data.realized||[]).map(row=>[row.instrument,row.value]));
    const sold = snapshot.complete && s.showSold ? (data.assetGrowth||[]).filter(row=>row.closed).map(row=>row.key)
      .filter(key=>!snapshot.positions.some(row=>row.key===key))
      .filter(key=>!filters.asset||key===filters.asset).map(key=>({key,label:data.instruments[key]||key,closed:true})) : [];
    const paid=quantities(observedPaid(data,filters,{...s,payout:"regular",currency:"RUB"})
      .map(row=>[row.instrument,row.amount?.value]));
    const rows = [...live,...sold].filter(row=>s.generalMode!=="bonds"||row.kind==="bond")
      .filter(row=>[row.label,row.ticker].some(text=>(text||"").toLowerCase().includes(s.search.toLowerCase())));
    const cost=knownSum(live.map(row=>row.cost));
    const accountSum=knownSum(snapshot.weights.map(row=>row.value));
    const total=filters.asset?knownSum(live.map(row=>row.value)):accountSum;
    const daily=filters.asset?knownSum(live.map(row=>row.daily)):snapshot.daily;
    const expected=knownSum((data.activity?.upcoming||[]).filter(row=>regularAnnouncement(row)&&
      (!filters.asset||row.instrument===filters.asset)&&row.snapshotEstimate?.currency==="RUB").map(row=>row.snapshotEstimate.value));
    const denominator=accountSum;
    if(s.sort==="name") rows.sort((a,b)=>a.label.localeCompare(b.label,"ru"));
    else rows.sort((a,b)=>(b[s.sort]??-Infinity)-(a[s.sort]??-Infinity));
    const columns={positions:[["units","Количество"],["value","Стоимость"],["cost","Себестоимость"],["weight","Доля"]],
      income:[["value","Стоимость"],["cost","Себестоимость"],["income","Получено ₽"]],
      gain:[["value","Стоимость"],["brokerGain","Текущий результат"],["daily","За сессию"],["realized","Результат продаж"]],
      bonds:[["units","Количество"],["value","Стоимость"],["maturity","Погашение"],["effective","Эффективная доходность"]]}[s.generalMode];
    return kpis([["Текущая стоимость",fmt(total,"₽"),!snapshot.complete&&!filters.asset?"Оценены не все счета":
      snapshot.asOf?time.format(new Date(snapshot.asOf))+" МСК":"Нет снимка оценки"],
      ["Себестоимость позиций",fmt(cost,"₽"),known(cost)],...(!filters.asset?[
        ["Прибыль за период"+returnLabel,fmt(returns.profit,"₽"),returns.profit==null?returnGap(data,returns.profitReason):"После вычета пополнений и выводов"],
        ["Годовой XIRR"+returnLabel,partial?reducedPercentage(returns.xirr.value):fmt(returns.xirr.value,"%"),
          returns.xirr.value==null?returnGap(data,returns.xirr.reason):"С учётом внешних потоков"]]:[]),
      ["Изменение за сессию",signed(daily,"₽"),"Брокерская оценка"],
      ["Регулярные выплаты",fmt(expected,"₽"),"Объявлено на ближайшие 12 месяцев"]])+
      returnsDisclosure(data,filters.returnCoverage)+
      heading("Остатки по валютам",`<details><summary>Показать денежные остатки</summary>${table([["currency","Валюта"],["value","Номинал"],["account","Счёт"]],
        snapshot.cash.map(row=>[escape(row.currency),fmt(row.value),escape(accounts.find(a=>a.id===row.account)?.name)]),"Остатки по валютам")}</details>`)+
      heading("Мои активы",toolbar(`<label>Поиск<input id="lab-search" data-lab="search" value="${escape(s.search)}"></label>`+
        select("generalMode","Поля",{positions:"Общее",income:"Дивиденды",gain:"Прибыль",bonds:"Облигации"},s.generalMode)+
        select("sort","Порядок",{value:"Стоимость",name:"Название",cost:"Себестоимость",daily:"За сессию"},s.sort)+
        `<label class="lab-check"><input type="checkbox" id="lab-showSold" data-lab="showSold"${s.showSold?" checked":""}> Показать закрытые позиции</label>`)+
        (s.showSold&&!snapshot.complete?aside("Закрытые позиции требуют полного текущего снимка."): "")+
        table([["label","Инструмент"],...columns],rows.map(row=>{
          const shown={...row, income:bucketValue(paid.get(row.key)), realized:bucketValue(realized.get(row.key)),
            weight:denominator>0&&row.value!=null?Number(row.value)/denominator*100:null};
          return [`<button type="button" class="link" data-row-details>${name(row)}</button>`+(row.closed?" <small>Закрыта</small>":""),...columns.map(([key])=>{
            if(key==="maturity")return escape(row.bond?.maturity||"—");
            if(key==="effective")return fmt(row.bond?.effective,"%");
            return valueCell(shown[key],key==="units"?"":key==="weight"?"%":"₽",
              ["brokerGain","realized","daily"].includes(key));
          })];
        }),"Мои активы",s.sort))+
      heading("Мои портфели",bars(snapshot.weights.map(row=>[accounts.find(a=>a.id===row.account)?.name||"Портфель",row.value]),"₽"));
  }

  const palette=["#128062","#6092d9","#a28ad7","#df954d","#319a9b","#d77869","#64749d"];
  function concentration(rows,title) {
    const parts=[...rows].filter(([,n])=>n!=null&&Number(n)!==0).sort((a,b)=>Math.abs(b[1])-Math.abs(a[1]));
    const total=parts.reduce((sum,[,n])=>sum+Math.abs(n),0);
    if(!total) return bars(rows,"₽");
    const slices=parts.length>palette.length
      ? [...parts.slice(0,6),["Другие",parts.slice(6).reduce((sum,[,n])=>sum+Math.abs(n),0)]]
      : parts;
    let start=0;
    const tips=[];
    const colors=slices.map(([label,value],i)=>{
      const stop=Math.min(100,start+Math.abs(value)/total*100);
      const slice=`${palette[i]} ${start}% ${stop}%`;
      tips.push([stop,`${label} · ${fmt(value,"₽")} · ${fmt(Math.abs(value)/total*100,"%")}`]);
      start=stop;
      return slice;
    });
    return `<div class="lab-concentration"><div class="lab-ring" aria-hidden="true" data-lab-ring="${colors.join(",")}" data-invest-ring="${escape(JSON.stringify(tips))}"><span>${fmt(total,"₽")}<small>${escape(title)}</small></span></div>
      ${table([["group","Группа"],["amount","Сумма"],["share","Доля"]],
        rows.map(([label,n])=>[escape(label),fmt(n,"₽"),n==null?"—":fmt(Math.abs(n)/total*100,"%")]),title)}</div>`;
  }

  function diversity(data, filters, s) {
    const positions=data.holdings.positions.filter(row=>!filters.asset||row.key===filters.asset);
    const key = row => ["instrument","kind"].includes(s.dimension)?kinds[row.kind]||"Другие классы":row[s.dimension]||"Не определено";
    const groups = new Map();
    for(const row of positions){
      const label=key(row);
      if(!groups.has(label))groups.set(label,[]);
      groups.get(label).push(row);
    }
    const amounts = map => [...map].map(([group,rows])=>[group,knownSum(rows.map(row=>row[s.basis]))]);
    return `<div class="lab-pair breakdown">`+heading("Распределение",toolbar(select("basis","База",{value:"По стоимости",cost:"По себестоимости"},s.basis)+
      select("dimension","Разрез",sections,s.dimension))+
      aside("Доли считаются от суммы абсолютных значений известных групп. Денежные остатки доступны на вкладке «Общее».")+
      (s.dimension==="instrument" ? concentration(positions.map(row=>[row.label,row[s.basis]]),"известные позиции")
        : concentration(amounts(groups),"известные группы"))+
      aside("Состав фондов требует отдельного источника. Валюта котировки показывает валюту расчётов."))+
      heading("Состав портфеля",amounts(groups).map(([label,value],i)=>
        `<details class="composition-group"${i===0?" open":""}><summary>${escape(label)} · ${fmt(value,"₽")}</summary>
        ${groups.get(label).map(row=>`<p class="between"><span>${name(row)}</span><b>${fmt(row[s.basis],"₽")}</b></p>`).join("")}</details>`
      ).join("")||hide("Нет позиций"))+"</div>";
  }

  function income(data,filters,s) {
    const availableCurrencies=[...new Set(["RUB",...(data.payouts?.posted||[]).map(row=>row.amount?.currency).filter(Boolean),
      ...(data.activity?.upcoming||[]).map(row=>row.amount?.currency).filter(Boolean)])];
    s={...s,currency:availableCurrencies.includes(s.currency)?s.currency:"RUB"};
    const history = observedPaid(data,filters,s);
    const positions=data.holdings.positions.filter(row=>!filters.asset||row.key===filters.asset);
    const byKey=new Map(positions.map(row=>[row.key,row]));
    const amounts = history.filter(row=>row.amount).map(row=>Number(row.amount.value));
    const earned=amounts.length ? amounts.reduce((a,b)=>a+b,0)
      : data.payouts?.postedCoverage==="complete"&&!history.some(row=>!row.amount)?0:null;
    const announcements = (data.activity?.upcoming||[]).filter(row=>(row.kind==="dividend"||row.kind==="coupon")
      && (s.payout==="regular"||row.kind===s.payout) && (!filters.asset||row.instrument===filters.asset)
      && (row.amount?.currency===s.currency||!row.amount));
    const payments=announcements.filter(row=>row.snapshotEstimate?.currency===s.currency);
    const announced = knownSum(payments.map(row=>row.snapshotEstimate.value));
    const regular = payments.filter(regularAnnouncement);
    const announcedRegular=knownSum(regular.map(row=>row.snapshotEstimate.value));
    const total=knownSum(positions.map(row=>row.value));
    const cost=knownSum(positions.map(row=>row.cost));
    const eligible = row => s.groupIncome==="sector" ? byKey.get(row.instrument)?.sector||"Сектор неизвестен"
      : byKey.get(row.instrument)?.label||row.label||data.instruments[row.instrument]||"Не определено";
    const groupRows = grouped=>[...grouped].map(([key,total])=>[key,bucketValue(total)]).sort((a,b)=>(b[1]??-Infinity)-(a[1]??-Infinity));
    const announcedRows = groupRows(quantities(payments.map(row=>[eligible(row),row.snapshotEstimate.value])));
    const paidByMonth = groupRows(quantities(history.map(row=>[row.date.slice(0,7),row.amount?.value]))).sort(([a],[b])=>a.localeCompare(b));
    const issuerCoverage=data.activity?.issuerCoverage;
    const calendarNote=issuerCoverage?.checked===0?"Календарь ещё не загружен. Нажмите «Обновить данные».":
      issuerCoverage?.checked<issuerCoverage?.total?"Календарь загружен частично.":"В выбранном разрезе нет оценённых объявлений.";
    const incomeBasis = announcedRows.length ? announcedRows : groupRows(quantities(history.map(row=>[eligible(row),row.amount?.value])));
    const controls = toolbar(select("payout","Вид",{regular:"Дивиденды и купоны",dividend:"Дивиденды",coupon:"Купоны"},s.payout)+
      (availableCurrencies.length>1?select("currency","Валюта",Object.fromEntries(availableCurrencies.map(code=>[code,code])),s.currency):"")+
      select("groupIncome","Разрез",{asset:"По активам",sector:"По секторам"},s.groupIncome)+
      select("incomeMode","Показать",{amount:"Суммы",yield:"Доходность к стоимости"},s.incomeMode));
    const payoutUnit=s.currency==="RUB"?"₽":s.currency;
    const amountRatio=(basis)=>fmt(s.currency==="RUB"&&announcedRegular!=null&&basis>0?announcedRegular/basis*100:null,"%");
    const rates=positions.map(row=>{
      const paid=regular.filter(event=>event.instrument===row.key);
      const sum=knownSum(paid.map(event=>event.snapshotEstimate.value));
      return [row.label,s.currency==="RUB"&&sum!=null&&row.value>0?sum/Number(row.value)*100:null];
    }).sort((a,b)=>(b[1]??-Infinity)-(a[1]??-Infinity));
    const monthlyTotals=new Map((data.activity?.months||[]).map(month=>{
      const types=s.payout==="regular"?["dividend","coupon"]:[s.payout];
      const values=types.map(key=>month.totals[key]?.[s.currency]).filter(v=>v!=null);
      const unknown=types.some(key=>month.unknownKinds?.includes(key));
      return [month.month,unknown?null:values.length?knownSum(values):month.coverage==="complete"?0:null];
    }));
    const endYear=Number(filters.to.slice(0,4));
    const years=[endYear-2,endYear-1,endYear].filter(year=>[...monthlyTotals.keys()].some(month=>month.startsWith(year+"-")));
    const months=Array.from({length:12},(_,month)=>{
      const monthNumber=String(month+1).padStart(2,"0");
      const label=new Date(Date.UTC(2020,month,1)).toLocaleDateString("ru-RU",{month:"long",timeZone:"UTC"});
      const cells=years.map(year=>monthlyTotals.get(`${year}-${monthNumber}`));
      return [label,cells];
    });
    return controls+kpis([["Фактически получено",fmt(earned,payoutUnit),history.some(row=>!row.amount)||data.payouts?.postedCoverage!=="complete"?"Показаны известные зачисления":""],
      ["Оценка объявленных выплат",fmt(announced,payoutUnit),issuerCoverage?`Проверено ${issuerCoverage.checked} из ${issuerCoverage.total} инструментов`:"Календарь ещё не загружен"],
      ["К текущей стоимости",amountRatio(total),"Известные регулярные выплаты"],["К себестоимости",amountRatio(cost),"Только рублёвая база"]])+
      `<div class="lab-pair">${heading("Доходность и размер выплат",s.incomeMode==="yield"?
        (rates.some(([,value])=>value!=null)?bars(rates,"%"):hide(calendarNote)):
        (announcedRows.length?bars(announcedRows,payoutUnit):aside("Зачисления за выбранный период")+bars(incomeBasis,payoutUnit)))}
      ${heading("Диверсификация дохода",aside(announcedRows.length?"По объявленным выплатам":"По зачислениям за период")+
        (s.currency==="RUB"?concentration(incomeBasis,"выплаты"):bars(incomeBasis,payoutUnit)))}</div>`+
      heading("Устойчивость дивидендов",aside("Оценка безопасности требует отдельного фундаментального рейтинга. В таблице доступны наблюдаемые выплаты и рост эмитента.")+
        table([["asset","Актив"],["growth","Среднегодовой рост"],["years","Подтверждённые годы"]],positions.filter(r=>r.kind==="share")
          .map(row=>[name(row),fmt(row.dividendGrowth?.value,"%"),row.dividendGrowth?`${row.dividendGrowth.from}–${row.dividendGrowth.to}`:"Нет полного периода"]),"Рост дивидендов эмитентов"))+
      `<div class="lab-pair">${heading("Будущие выплаты",(payments.length?bars(groupRows(quantities(payments.map(row=>[row.date.slice(0,7),row.snapshotEstimate.value])))
        .sort(([a],[b])=>a.localeCompare(b)),payoutUnit):hide(calendarNote))+
        (announcements.length?`<details><summary>Объявленные события</summary>${table([["asset","Бумага"],["date","Дата"],["each","На бумагу"],["amount","Оценка"]],
          announcements.map(row=>[escape(eligible(row)),escape(row.date),fmt(row.amount?.value,payoutUnit),fmt(row.snapshotEstimate?.value,payoutUnit)]),"Объявленные события")}</details>`:"")+
        `<a href="#invest/payouts${filters.account?"/"+encodeURIComponent(filters.account):""}">Календарь выплат</a>`)}
      ${heading("Полученные выплаты",bars(paidByMonth,payoutUnit))}</div>
      <div class="lab-pair">${heading("Зачисления по активам",bars(groupRows(quantities(history.map(row=>[eligible(row),row.amount?.value]))),payoutUnit))}
      ${heading("Выплаты год к году",filters.asset?aside("Годовую сводку можно открыть без фильтра по одному активу."):
        years.length?yearBars(years,months,payoutUnit):hide("Нет истории выплат по месяцам."))}</div>`;
  }

  const benchmarkSymbols = s => s.benchmark==="none"?[]:s.benchmark==="both"?["IMOEX","MCFTR"]:[s.benchmark];
  function profitLines(data,s) {
    const lines=[data.growth.profit,...benchmarkSymbols(s).map(symbol=>data.benchmarks?.[symbol]?.growth?.profit||[])];
    const active=lines.filter(line=>line.some(row=>row.value!=null));
    if(active.length<2)return lines;
    const firstDates=active.slice(1).map(line=>new Set(line.filter(row=>row.value!=null).map(row=>row.date)));
    const first=lines[0].find(row=>row.value!=null&&firstDates.every(dates=>dates.has(row.date)))?.date;
    if(!first)return [lines[0],...lines.slice(1).map(()=>[])];
    return lines.map(line=>{
      const base=Number(line.find(row=>row.date===first)?.value);
      return line.map(row=>({...row,value:row.date>=first&&row.value!=null?Number(row.value)-base:null}));
    });
  }
  const charts = {
    price:(data,s)=>[data.series.points,...benchmarkSymbols(s).map(symbol=>data.benchmarks?.[symbol]?.points)],
    profit:profitLines,
  };
  const legends = (chart,s) => [s.assetLabel||(chart==="profit"?"Прибыль портфеля":"Портфель"),...benchmarkSymbols(s)];
  function chartScope(data,s,filters) {
    const asset=filters?.asset;
    if(asset){
      const points=data.series.points.map(row=>({...row,value:!row.positions||Object.hasOwn(row.unpriced||{},asset)?null:row.positions[asset]??"0"}));
      return [{...data,series:{...data.series,points}},{...s,benchmark:"none",assetLabel:data.instruments[asset]||"Выбранный актив"}];
    }
    if(data.series.points.some(row=>row.value!=null))return [data,s];
    const paired=data.series.points.filter(row=>row.confirmedSubtotal!=null&&!Object.keys(row.unknownCash||{}).length
      && Object.keys(row.positions||{}).length>0).map(row=>[row,JSON.stringify(Object.keys(row.unpriced||{}).sort())]);
    const usage=quantities(paired.map(([,key])=>[key,1]));
    const group=[...usage].sort(([first,a],[second,b])=>b.total-a.total||first.length-second.length)[0]?.[0];
    if(!group)return [data,s];
    const selected=new Map(paired.filter(([,key])=>key===group).map(([row])=>[row.date,row.confirmedSubtotal]));
    const points=data.series.points.map(row=>({...row,value:selected.get(row.date)??null}));
    return [{...data,series:{...data.series,points}},{...s,partialPrice:true,benchmark:"none",assetLabel:"Оценённая часть"}];
  }
  function lineBlock(chart,data,s) {
    const points=charts[chart](data,s)[0];
    if (!points.some(row=>row.value!=null)) return hide(returnGap(data,"incomplete_valuation"));
    const names=legends(chart,s);
    return `<figure class="lab-figure"><canvas width="1080" height="268" role="img" data-analysis-line="${chart}" aria-label="${escape(names.join(", "))}"></canvas>
      <figcaption>${names.map((name,i)=>`<span class="lab-series-${i}">${escape(name)}</span>`).join("")}</figcaption>
      <label>Дата графика <input id="lab-point-${chart}" type="range" min="0" max="${Math.max(0,points.length-1)}" value="${Math.max(0,points.length-1)}"></label>
      <output for="lab-point-${chart}"></output></figure>`;
  }

  function growth(data,filters,s) {
    if(filters.asset){
      const result=(data.assetGrowth||[]).find(row=>row.key===filters.asset);
      return heading("Стоимость выбранного актива",lineBlock("price",...chartScope(data,s,filters)))+
        heading("Результат за период",kpis([["Прибыль по активу",fmt(result?.value,"₽"),"С учётом известных движений"],["К расчётной базе",fmt(result?.percent,"%"),"Оценка начала и покупки периода"]]));
    }
    const monthly=data.growth.monthly.map(row=>[row.month,row[s.growthUnit==="percent"?"percent":"value"]]);
    const current = data.assetGrowth||[];
    const rankingKey=s.growthUnit==="percent"?"percent":"value";
    const benchmarkStatus=benchmarkSymbols(s).map(code=>data.benchmarks?.[code]?.reason?
      `${code} · ${reason(data.benchmarks[code].reason)}`:"").filter(Boolean);
    const [chartData,chartOptions]=chartScope(data,s,filters);
    const missing=Object.keys(data.series.points.at(-1)?.unpriced||{}).map(key=>data.instruments[key]||"Бумага без котировки");
    const priceStatus=chartOptions.partialPrice?aside("На графике показан сопоставимый подытог по оценённым позициям и деньгам. Полная оценка в выбранном периоде недоступна.")+
      (missing.length?aside(`На конец периода без оценки: ${missing.join(", ")}.`):""):"";
    const profit=s.growthChart==="profit";
    const switcher=`<div class="periods" role="group" aria-label="График">${["price","profit"].map((key,k)=>
      `<button id="lab-mode-${key}" data-growth="${key}" aria-pressed="${Boolean(k)===profit}">${k?"Прибыль":"Стоимость"}</button>`).join("")}</div>`;
    return heading("Динамика портфеля",switcher+(chartOptions.partialPrice&&!profit?"":toolbar(select("benchmark","Сравнение",{both:"IMOEX и MCFTR",IMOEX:"IMOEX",MCFTR:"MCFTR",none:"Только портфель"},s.benchmark)))+
      (profit ? lineBlock("profit",data,s)+aside("Прибыль портфеля и индексов сопоставляется с момента их первой общей оценки при выбранном сравнении. Чистые внешние потоки вычитаются.") :
        priceStatus+lineBlock("price",chartData,chartOptions))+benchmarkStatus.map(aside).join("")+
      (chartOptions.partialPrice?"":aside("Бенчмарки моделируют те же внешние денежные потоки в рублях.")))+
      heading("Динамика прибыли по месяцам",toolbar(select("growthUnit","Единица",{percent:"Проценты",value:"Рубли"},s.growthUnit))+
        (monthly.some(([,amount])=>amount!=null)?bars(monthly,s.growthUnit==="percent"?"%":"₽"):hide(returnGap(data,"incomplete_valuation"))))+
      heading("Прибыльность активов",bars([...current].sort((a,b)=>(b[rankingKey]??-Infinity)-(a[rankingKey]??-Infinity))
        .map(row=>[data.instruments[row.key]||row.key,row[rankingKey]]),rankingKey==="percent"?"%":"₽")+
        aside("Оценки, сделки и зачисления известного актива. Процент рассчитан к оценке на начало и сумме покупок. Общие расходы портфеля отдельно."));
  }

  const reason = code=>({
    few_market_observations:"Нужно не менее 20 сопоставимых закрытий", rate_required:"Укажите безрисковую ставку",
    no_volatility:"Нулевая волатильность",no_index_volatility:"Нет изменчивости индекса",no_downside:"Нет отрицательных отклонений",
    cash_flow_boundary_unknown:"Нет оценок на границах внешних потоков",incomplete_valuation:"История оценок неполная",
    nonpositive_opening:"Нет положительной базы на начало интервала",
    journal_coverage_missing:"Нужна подтверждённая история операций. Откройте журнал и загрузите операции",
    currency_trade_unverified:"Не определена вторая валюта в сделке", unsupported_trade_units:"В журнале есть неподдерживаемый тип сделки",
    missing_quote:"Не хватает цены закрытия по одной из позиций",missing_bond_terms:"Не хватает номинала или НКД облигаций",
    unclassified_operation:"В журнале есть операция с неподтверждённым влиянием на баланс",missing_fx:"Не хватает подтверждённого курса валюты",
    unverified_flow:"Не подтверждены все пополнения, выводы или переводы по счёту",no_account_in_period:"Счёт ещё не был открыт или уже был закрыт",
    unpriced_position_other_gaps:"Для пересчёта нужна подтверждённая оценка остальных активов и остатков",
    unpriced_position_activity:"Для пересчёта нужно подтвердить движение этих бумаг и связанные выплаты за период",
    benchmark_index_unavailable:"Нет котировок индекса в этом периоде",benchmark_portfolio_unavailable:"Для сравнения пока нет оценки портфеля",
    benchmark_no_overlap:"Нет общей даты с оценкой портфеля",benchmark_flow_unpriced:"Нет цены индекса на дату денежного потока",
    rate_limit:"Т‑Инвестиции ограничили частоту запросов",broker_pause_active:"Пауза из-за лимита Т‑Инвестиций",
    reference_unavailable:"Не ответил справочный источник",reference_schema_unavailable:"Справочный источник вернул неожиданный формат",
    reference_calendar_partial:"Мосбиржа подтвердила расписание только для части дней",reference_period_empty:"Справочник не вернул наблюдений за период",
    unavailable:"Источник не предоставил часть данных",timeout:"Истекло время ответа источника",disconnected:"Подключите ключ Т‑Инвестиций",
    no_root:"Для этих денежных потоков XIRR не имеет решения",multiple_roots:"Для этих денежных потоков у XIRR несколько решений",
  })[code]||"Расчёт не подтверждён";
  function returnGap(data,code) {
    if(code&&code!=="incomplete_valuation")return reason(code);
    const endpoints=[data.series?.opening?.reason,data.series?.points?.at(-1)?.reason];
    const gaps=endpoints.filter(Boolean);
    if(!gaps.length)return reason("incomplete_valuation");
    return [...new Set(gaps.map(reason))].join(". ");
  }
  function metrics(data,filters) {
    const partial = filters.returnCoverage?.profit != null ? filters.returnCoverage : null;
    const xirr = partial?.xirr || data.returns.xirr;
    if(filters.asset) return hide("Эти метрики сравнивают весь выбранный портфель с рынком.");
    const shares=data.holdings.positions.filter(row=>row.kind==="share"&&row.value>0);
    const covered=shares.filter(row=>Number(row.pe)>0);
    const total=knownSum(shares.map(row=>row.value)), peBase=knownSum(covered.map(row=>row.value));
    const earnings=covered.reduce((sum,row)=>sum+Number(row.value)/Number(row.pe),0);
    const weighted=earnings>0?peBase/earnings:null;
    const risk=data.risk || {};
    const exact=data.returns.twr;
    const twr=exact?.value!=null?exact:data.closingTwr||exact;
    const row = (label,tag,unit)=>[label,fmt(tag?.value,unit),tag?.value==null?reason(tag?.reason):""];
    return heading("Доходность и оценка",kpis([[exact?.value!=null?"TWR":"Оценочный TWR",fmt(twr?.value,"%"),
      twr?.value==null?reason(twr?.reason):exact?.value!=null?"За выбранный период":"Внешние потоки отнесены к закрытию дня"],
      ["XIRR"+(partial?exclusionLabel(partial):""),partial?reducedPercentage(xirr.value):fmt(xirr.value,"%"),
        xirr.value==null?returnGap(data,xirr.reason):"Годовая денежно-взвешенная доходность"],["P/E акций",fmt(weighted,"×"),
        total>0?fmt((peBase||0)/total*100,"%")+" стоимости оценённых акций охвачено":"Нет оценённых акций"]])+
      returnsDisclosure(data,filters.returnCoverage))+
      heading("Доходность с учётом риска",`<form class="lab-tools" id="lab-risk-form"><label>Безрисковая ставка, % годовых
        <input type="number" min="-99.99" max="100" step=".01" name="rate" value="${escape(filters.rate)}"></label>
        <button type="submit" class="light">Применить ставку</button></form>`+
        aside(`Рублёвый ориентир MCFTR. Сопоставимых интервалов: ${risk.observations||0}. Дневные потоки отнесены к закрытию дня.`)+
        table([["metric","Показатель"],["value","Значение"],["cond","Состояние"]],
          [row("Волатильность",risk.volatility,"%"),row("Бета",risk.beta,""),row("Коэффициент Шарпа",risk.sharpe,""),row("Коэффициент Сортино",risk.sortino,"")],"Метрики риска"));
  }

  function bonds(data,filters,s) {
    const positions=data.holdings.positions.filter(row=>row.kind==="bond"&&(!filters.asset||row.key===filters.asset));
    const valued=positions.filter(row=>row.value>0);
    const avg=key=>{
      const rows=valued.filter(row=>row.bond?.[key]!=null);
      const base=knownSum(rows.map(row=>row.value));
      return [base?rows.reduce((total,row)=>total+Number(row.value)*Number(row.bond[key]),0)/base:null,rows.length];
    };
    const notes = ([,count]) => `Оценено выпусков ${count} из ${valued.length}`;
    const summary = [["Текущая доходность","current","%"],["Простая к погашению","simple","%"],
      ["Эффективная доходность","effective","%"],["Дюрация Маколея","duration","лет"]].map(([label,key,unit])=>{
      const computed=avg(key);
      return [label,fmt(computed[0],unit),notes(computed)];
    });
    const now=data.activity?.today || data.holdings.asOf?.slice(0,10);
    const duration = event => now&&event ? Math.max(0,Date.parse(event)-Date.parse(now))/86400000:null;
    const type=row=>row.sector==="government"?"Государственные":row.sector?"Другие эмитенты":"Тип не подтверждён";
    const period=row=>{
      const remaining=duration(row.bond?.maturity);
      return remaining==null?"Срок неизвестен":remaining<=365?"До года":remaining<=1826?"От года до 5 лет":"Свыше 5 лет";
    };
    const grouped=[...quantities(positions.map(row=>[s.bondGroup==="type"?type(row):period(row),row.value]))]
      .map(([label,sum])=>[label,bucketValue(sum)]);
    const maturities=positions.map(row=>({row,due:duration(row.bond?.maturity),
      offer:row.bond?.offers?.find(day=>!now||day>=now)})).sort((a,b)=>(a.due??Infinity)-(b.due??Infinity));
    const horizon=Math.max(1,...maturities.flatMap(item=>[item.due||0,duration(item.offer)||0]));
    const limit=maturities.flatMap(item=>[item.row.bond?.maturity,item.offer]).filter(Boolean).sort().at(-1);
    const timeline=now&&limit&&limit>=now?`<div class="lab-timeline-label"><span>${escape(now)}</span><span>${escape(limit)}</span></div>`:"";
    return kpis(summary)+heading("Облигации в портфеле",toolbar(select("bondGroup","Разрез",{type:"Тип",maturity:"Срок"},s.bondGroup))+
      concentration(grouped,"известная оценка"))+heading("Погашения и оферты",
        table([["asset","Выпуск"],["duration","Срок от даты снимка",timeline],["maturity","Погашение"],["offer","Оферта"]],maturities.map(({row,due,offer})=>[
          name(row),due==null&&!offer?"—":`<div class="lab-bond-track" aria-hidden="true">${due==null?"":
            `<span class="lab-bond-duration" data-lab-offset="${100*due/horizon}"></span>`}${offer&&now?
            `<span class="lab-bond-offer" data-lab-offset="${100*duration(offer)/horizon}"></span>`:""}</div>`,
          escape(row.bond?.maturity||"—"),escape(offer||"—"),
        ]),"Погашения и оферты")+aside("Зелёная черта доходит до даты погашения. Ромб отмечает ближайшую известную оферту."));
  }

  const views = {general:(data,filters,s,accounts)=>general(data,accounts,filters,s),diversity,income,growth,metrics,bonds};
  const exclusionLabel = partial=>partial.positions.length===1?" · без 1 позиции":` · без ${partial.positions.length} позиций`;
  const precisePercentage = new Intl.NumberFormat("ru-RU",{maximumFractionDigits:5});
  const reducedPercentage = val=>val==null?"—":precisePercentage.format(Number(val))+" %";
  function returnsDisclosure(data,coverage) {
    if(!coverage?.positions.length)return "";
    const applied=coverage.profit!=null;
    const currentLabels=new Map(data.holdings.positions.map(row=>[row.key,row.label]));
    const items=coverage.positions.map(row=>{
      const label=currentLabels.get(row.instrument)||data.instruments?.[row.instrument];
      const title=row.name||row.ticker||row.isin||(label!==row.instrument&&label);
      const identifiers=[...new Set([row.ticker,row.isin].filter(value=>value&&value!==title))].join(" · ");
      const dates=row.missingDates.map(day=>day.split("-").reverse().join(".")).join(", ");
      return `<li><strong>${escape(title||"Бумага без названия")}</strong>${identifiers||!title
        ?` <small>${escape(identifiers||row.instrument)}</small>`:""}
        <div class="lab-note">Нет подтверждённой цены закрытия на ${escape(dates)}</div></li>`;
    }).join("");
    return `<details class="lab-return-details" id="lab-return-details">
      <summary id="lab-return-details-summary">${applied?"Какие бумаги исключены":"У каких бумаг нет котировок"} (${coverage.positions.length})</summary>
      ${aside(applied?"Исключение действует для прибыли и XIRR за выбранный период.":reason(coverage.reason))}
      <ul>${items}</ul></details>`;
  }
  const phaseNames={payouts:"Календарь выплат",history:"Котировки и история",profiles:"Метрики и справочник"};
  const presets = {current:"Текущий месяц",week:"7 дней",month:"1 месяц",quarter:"3 месяца",half:"6 месяцев",ytd:"С начала года",year:"1 год",five:"5 лет",all:"Доступная история"};
  function assetChoices(data,tab) {
    if(tab==="metrics")return {};
    const current=(data?.holdings?.positions||[]).filter(row=>tab!=="bonds"||row.kind==="bond").map(row=>[row.key,row.label]);
    const historical=tab==="bonds"?[]:(data?.assetGrowth||[]).map(row=>[row.key,data.instruments?.[row.key]||row.key]);
    return Object.fromEntries([...historical,...current]);
  }
  const validAsset = (data,filters) => Object.hasOwn(assetChoices(data,filters.tab),filters.asset) ? filters.asset : "";
  function statusText(refresh) {
    if(!refresh||refresh.state==="idle")return "";
    if(refresh.state==="loading"){
      const stage=phaseNames[refresh.phase]||"Проверяем доступ к Т‑Инвестициям";
      if(refresh.retryAt)return `${stage} · Пауза до ${time.format(new Date(refresh.retryAt))} МСК. Обновление продолжится автоматически.`;
      return `${stage} · ${refresh.total?`${refresh.done} из ${refresh.total}`:"загрузка…"}`;
    }
    if(refresh.state==="ready")return "Данные обновлены";
    if(refresh.state==="busy")return "Другое обновление уже запущено";
    const problems=Object.entries(refresh.phases||{}).filter(([,state])=>state.reason)
      .map(([phase,state])=>`${phaseNames[phase]} · ${[...new Set((state.failures||[state.reason]).map(reason))].join(", ")}`);
    return [refresh.state==="partial"?"Часть данных обновлена":"Обновление прервано",...(problems.length?problems:[reason(refresh.reason)])].join(". ");
  }
  function render(state) {
    const {route,analysisFilters,overview,analytics:data,analyticsError}=state;
    const accounts=overview?.accounts||[];
    const scope=route.account||"";
    const filters={...analysisFilters,account:scope,asset:validAsset(data,analysisFilters)};
    if(state.homePrefs?.excludeUnpricedReturns&&!filters.asset)filters.returnCoverage=data?.returnsWithoutPositions;
    const s={...options,...state.analysisOptions};
    const assets=assetChoices(data,filters.tab);
    const refresh=data?.refresh;
    const notice=analyticsError||statusText(refresh);
    const preset=Object.hasOwn(presets,filters.preset)?filters.preset:
      filters.preset==="custom"?"custom":locationDefaultPeriod(filters);
    return `<div class="lab-workspace"><h1>Аналитика</h1>
      <select id="lab-section" aria-label="Раздел аналитики">${Object.entries(tabs).map(([tab,title])=>
        `<option value="${tab}"${tab===filters.tab?" selected":""}>${title}</option>`).join("")}</select>
      <nav class="lab-tabs" aria-label="Разделы аналитики">${Object.entries(tabs).map(([tab,title])=>
        `<a href="${escape(link(scope,{...filters,tab,asset:validAsset(data,{...filters,tab})}))}"${tab===filters.tab?' aria-current="page"':""}>${title}</a>`).join("")}</nav>
      <div class="lab-tools lab-filters">
        ${select("account","Портфель",Object.fromEntries([["","Все портфели"],...accounts.map(a=>[a.id,a.name])]),scope,"data-lab-route")}
        ${select("preset","Период",{range:"Выбранный диапазон",...presets,custom:"Свой период…"},preset,"data-lab-preset")}
        ${Object.keys(assets).length?select("asset","Инструмент",{"":"Все инструменты",...assets},filters.asset,"data-lab-route"):""}
        <button type="button" class="light" id="invest-analytics-refresh"${refresh?.state==="loading"?" disabled":""}>Обновить данные</button>
      </div>
      ${preset==="custom"?`<form class="lab-tools" id="lab-filters">
        <label>С <input id="lab-from" type="date" name="from" value="${escape(filters.from)}" required></label>
        <label>По <input id="lab-to" type="date" name="to" value="${escape(filters.to)}" required></label>
        <button type="submit" class="light">Применить</button>
      </form>`:""}
      <p class="note lab-context">История ${escape(filters.from)} — ${escape(filters.to)} ·
        <a href="#invest/operations${scope?"/"+encodeURIComponent(scope):""}">Журнал операций</a></p>
      ${data?.holdings&&filters.tab!=="metrics"&&analysisFilters.asset&&!filters.asset?aside("Инструмент недоступен в этой выборке."):""}
      ${notice?`<p class="note" role="status">${escape(notice)}</p>`:""}
      ${state.homePrefs?.masked ? aside("Суммы и графики скрыты.") : data?.holdings ? views[filters.tab](data,filters,s,accounts) :
        !analyticsError ? '<p class="note" role="status">Читаем локальные данные…</p>' : ""}</div>`;
  }

  function locationDefaultPeriod(filters) {
    return filters.from===filters.to?.slice(0,7)+"-01"?"current":"range";
  }

  function period(name, today, accounts) {
    const last = new Date(today.getTime()-21*3600000);
    const lastDate = last.toISOString().slice(0,10);
    const start = new Date(last);
    if(name==="current")start.setUTCDate(1);
    else if(name==="ytd") start.setUTCMonth(0,1);
    else if(name==="all"){
      const active = accounts.map(a=>formDate(a.openedAt?.slice(0,10))).filter(Boolean).sort();
      start.setUTCDate(start.getUTCDate()-1829);
      const floor=start.toISOString().slice(0,10);
      const since=active.length && active[0]>floor && active[0]<=lastDate ? active[0]:floor;
      return {from:since,to:lastDate};
    } else if(name==="week") start.setUTCDate(start.getUTCDate()-6);
    else {
      const months={month:1,quarter:3,half:6,year:12,five:60}[name];
      const day=start.getUTCDate();
      start.setUTCMonth(start.getUTCMonth()-months,1);
      const length=new Date(Date.UTC(start.getUTCFullYear(),start.getUTCMonth()+1,0)).getUTCDate();
      start.setUTCDate(Math.min(day,length));
      start.setUTCDate(start.getUTCDate()+1);
    }
    return {from:start.toISOString().slice(0,10),to:lastDate};
  }

  function draw(view,data,settings,filters) {
    for(const ring of view.querySelectorAll("[data-lab-ring]")){
      ring.style.setProperty("--lab-ring","conic-gradient("+ring.dataset.labRing+")");
    }
    for(const marker of view.querySelectorAll("[data-lab-offset]")){
      marker.style.setProperty("--lab-offset",`${Number(marker.dataset.labOffset)}%`);
    }
    const preferences={...options,...settings};
    const priceScope=chartScope(data,preferences,filters?{...filters,asset:validAsset(data,filters)}:filters);
    for(const canvas of view.querySelectorAll("[data-analysis-line]")){
      const kind=canvas.dataset.analysisLine;
      const [scoped,s]=kind==="profit"?[data,preferences]:priceScope;
      const names=legends(kind,s);
      const lines=charts[kind](scoped,s);
      const dates=lines[0].map(row=>row.date);
      const lookup=lines.map(line=>new Map((line||[]).map(row=>[row.date,row.value])));
      const values=lines.flatMap(line=>(line||[]).map(row=>row.value)).filter(n=>n!=null).map(Number);
      const min=Math.min(...values), max=Math.max(...values), span=Math.max(1,max-min);
      const ctx=canvas.getContext("2d"), plot=canvas.parentElement, slider=plot.querySelector("input"), output=plot.querySelector("output");
      const scale=Math.min(2.8,Math.max(1,980/(canvas.clientWidth||980)));
      const left=Math.round(88*scale), width=1054-left;
      const x=i=>left+width*i/Math.max(1,dates.length-1), y=n=>216-(Number(n)-min)*194/span;
      const selected=Number(slider.value);
      function axisLabel(text,x,y,maxWidth) {
        const aspect=canvas.clientHeight?canvas.height*canvas.clientWidth/(canvas.width*canvas.clientHeight):1;
        if(aspect!==1){
          ctx.save();
          ctx.translate(x,y);
          ctx.scale(1,aspect);
          ctx.fillText(text,0,0,maxWidth);
          ctx.restore();
        }else ctx.fillText(text,x,y,maxWidth);
      }
      function update() {
        const i=Number(slider.value), day=dates[i];
        output.textContent=`${day} · ${names.map((name,j)=>name+" "+fmt(lookup[j].get(day),"₽")).join(" · ")}`;
        slider.setAttribute("aria-valuetext",day);
        ctx.clearRect(0,0,canvas.width,canvas.height);
        ctx.font=`${Math.round(12*scale)}px Manrope, sans-serif`;
        for(let level=0;level<=4;level++){
          const n=min+span*level/4, yy=y(n);
          ctx.fillStyle="#c6dcd1";
          axisLabel(fmt(n),6,yy+4,left-15);
          ctx.fillStyle="#ffffff25";
          ctx.fillRect(left,yy,width,scale);
        }
        ctx.fillStyle="#8c9b89";
        ctx.fillRect(x(i),19,scale,197);
        lookup.forEach((line,j)=>{
          ctx.strokeStyle=["#bbf995","#86bdff","#ffc89a"][j];
          ctx.setLineDash(j?[6,4]:[]);
          ctx.lineWidth=3*scale;
          ctx.beginPath();
          let adjacent=false;
          for(const [k,d] of dates.entries()){
            const v=line.get(d);
            if(v==null){adjacent=false;continue;}
            if(adjacent)ctx.lineTo(x(k),y(v));
            else {ctx.moveTo(x(k),y(v));ctx.lineTo(x(k)+1,y(v));}
            adjacent=true;
          }
          ctx.stroke();
        });
        ctx.fillStyle="#c6dcd1";
        axisLabel(dates[0],left,255,width/2);
        ctx.textAlign="right";
        axisLabel(dates.at(-1),1054,255,width/2);
        ctx.textAlign="left";
      }
      function reveal(event){
        if(event.type==="pointermove"&&event.pointerType==="touch"&&!event.buttons)return;
        const rect=canvas.getBoundingClientRect();
        const sample=(event.clientX-rect.left)*canvas.width/rect.width;
        const next=Math.max(0,Math.min(dates.length-1,Math.round((sample-left)*(dates.length-1)/width)));
        if(next!==Number(slider.value)){slider.value=next;update();}
        globalThis.financeInvestChartDetails?.show(canvas,output.textContent,event);
      }
      canvas.addEventListener("pointermove",reveal);
      canvas.addEventListener("click",reveal);
      canvas.addEventListener("pointerleave",()=>globalThis.financeInvestChartDetails?.show(canvas,""));
      slider.value=selected;
      slider.addEventListener("input",update);
      slider.addEventListener("keydown",event=>{
        if(event.key==="Escape"){slider.value=slider.max;update();}
      });
      update();
    }
  }
  return {render,draw,routeSettings,link,period};
})();
