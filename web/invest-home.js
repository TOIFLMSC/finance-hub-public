"use strict";

globalThis.financeInvestHome = (() => {
  const kinds = {dividend:"Дивиденды", coupon:"Купоны", redemption:"Погашение", amortization:"Амортизация"};
  const periodOptions = {year:"С начала года", rolling:"Последние 12 месяцев", available:"Вся доступная история"};
  const monthFormat = new Intl.DateTimeFormat("ru-RU", {month:"short", timeZone:"UTC"});
  const dateFormat = new Intl.DateTimeFormat("ru-RU", {day:"numeric", month:"short", year:"numeric", timeZone:"UTC"});
  const escape = value => String(value).replace(/[&<>"']/g, char => ({
    "&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;",
  })[char]);
  const money = (value, currency) => new Intl.NumberFormat("ru-RU", {
    style:"currency", currency, maximumFractionDigits:2,
  }).format(value);
  const date = value => dateFormat.format(new Date(value + "T00:00:00Z"));
  const monthLabel = value => monthFormat.format(new Date(value + "-01T00:00:00Z"));
  const select = (key, label, value, options) => `<label>${label}<select id="home-${key}" data-home-filter="${key}">
    ${Object.entries(options).map(([id, title]) => `<option value="${escape(id)}"${id === value ? " selected" : ""}>${escape(title)}</option>`).join("")}
    </select></label>`;
  const controls = filters => `<div class="home-filters">
    ${select("currency", "Валюта выплат", filters.currency, filters.currencies)}
    ${select("kind", "Вид выплат", filters.kind, {regular:"Дивиденды и купоны", dividend:kinds.dividend, coupon:kinds.coupon})}
    ${select("period", "Период", filters.period, periodOptions)}
    ${select("group", "Группировка", filters.group, {month:"По месяцам",year:"По годам"})}
    </div>`;
  const totalText = (value, currency) => value == null ? "—" : escape(money(value, currency));
  const chart = (rows, currency, labels, caption, average = null) => {
    if (!rows.length) return '<p class="empty">За выбранный период данных пока нет.</p>';
    const values = rows.flatMap(row=>row.values.filter(value=>value!=null));
    const top = Math.max(1,...values), bottom = Math.min(0,...values);
    const range = top - bottom;
    const coordinates = value => (Math.abs(value || 0)/range)*100;
    const key = row => row.label || monthLabel(row.month);
    const labelText = row => row.values.map((value, index) => labels[index] + " · " + (
      value == null ? (row.missing || "Нет покрытия") : money(value, currency)
    )).join(". ");
    return `<div class="home-plot-wrap"><div class="home-plot" role="group" aria-label="${escape(caption)}">
      ${rows.map(row => `<div class="home-plot-group" tabindex="0" aria-label="${escape(key(row)+" · "+labelText(row))}" data-invest-tip="${escape(key(row) + " · " + labelText(row))}">
        <div class="home-plot-bars" data-home-baseline="${(top/range*100).toFixed(2)}%">
          ${average != null ? `<i class="home-average" data-home-average="${((top-average)/range*100).toFixed(2)}%"></i>` : ""}
          ${row.values.map((value, index) => `<div class="home-bar-slot"><i class="home-bar series-${index}
          ${value == null ? " unknown" : value < 0 ? " negative" : ""}" data-home-bar="${coordinates(value).toFixed(2)}%"></i></div>`).join("")}</div>
        <span>${escape(key(row))}</span></div>`).join("")}</div></div>
      ${labels.length > 1 ? `<ul class="home-legend">${labels.map((label,index) => `<li><i class="series-${index}"></i>${escape(label)}</li>`).join("")}</ul>` : ""}
      <details data-home-details="${escape(caption)}"><summary>Данные графика</summary><table class="home-table">
        <thead><tr><th scope="col">Период</th>${labels.map(label=>`<th scope="col">${escape(label)}</th>`).join("")}<th scope="col">Покрытие</th></tr></thead>
        <tbody>${rows.map(row => `<tr><th scope="row">${escape(row.fullLabel || key(row))}</th>
          ${row.values.map(value => `<td>${totalText(value,currency)}</td>`).join("")}<td>${escape(row.note || (row.values.includes(null) ? row.missing || "Нет покрытия" : "Есть данные"))}</td></tr>`).join("")}</tbody></table></details>`;
  };
  const monthsInWindow = (months, today, period) => {
    if (period === "available") return months;
    if (period === "year") return months.filter(item => item.month.startsWith(today.slice(0,4)));
    return months.slice(-12);
  };
  const sum = items => {
    const known = items.filter(value => value != null);
    return known.length ? known.reduce((total,value) => total + value,0) : null;
  };
  const factKinds = filters => filters.kind === "regular" ? ["coupon","dividend"] : [filters.kind];
  const missingAmount = (item, filters) => factKinds(filters).some(key=>item.unknownKinds?.includes(key));
  function monthlyValue(item, filters) {
    const keys = factKinds(filters);
    const amount = sum(keys.map(kind => {
      const raw = item.totals[kind]?.[filters.currency];
      return raw === undefined ? null : Number(raw);
    }));
    return amount ?? (item.coverage === "complete" && !missingAmount(item,filters) ? 0 : null);
  }
  function postedRows(items, filters) {
    const groups = new Map();
    for (const item of items) {
      const isYear = filters.group === "year";
      const key = isYear ? item.month.slice(0,4) : item.month;
      if (!groups.has(key)) groups.set(key,{month:item.month, fullLabel:key,
        label:isYear ? key : undefined, values:[], incomplete:false, inactive:true});
      const group = groups.get(key);
      group.values.push(monthlyValue(item, filters));
      group.incomplete ||= ["partial","unconfirmed"].includes(item.coverage) || missingAmount(item,filters);
      group.inactive &&= item.coverage === "inactive";
    }
    return [...groups.values()].map(group => {
      const value = sum(group.values);
      return {...group, values:[value], note:group.inactive ? "Счёт не действовал"
        : group.incomplete ? value == null ? "Нет покрытия" : "Часть периода" : "Есть данные"};
    });
  }
  function comparison(items, filters) {
    const years = [...new Set(items.map(item=>item.month.slice(0,4)))].slice(-2);
    const monthValues = new Map(items.map(item=>[item.month,monthlyValue(item,filters)]));
    const rows = Array.from({length:12}, (_,index) => {
      const month = String(index+1).padStart(2,"0");
      return {month:`2000-${month}`, values:years.map(year=>monthValues.get(`${year}-${month}`) ?? null)};
    });
    return years.length ? chart(rows,filters.currency,years,"Сравнение выплат по годам") : "";
  }
  function upcomingRows(data, currency, redemptions) {
    const byMonth = new Map();
    const origin = new Date(data.today.slice(0,7) + "-01T00:00:00Z");
    for(let index=0;index<12;index+=1){
      const next = new Date(Date.UTC(origin.getUTCFullYear(),origin.getUTCMonth()+index,1));
      const month = next.toISOString().slice(0,7);
      byMonth.set(month, {month, fullLabel:month, values:[null], missing:"Оценка недоступна"});
    }
    for (const event of data.upcoming) {
      if (!redemptions && !["dividend","coupon"].includes(event.kind)) continue;
      if (event.snapshotEstimate?.currency !== currency) continue;
      const month = byMonth.get(event.date.slice(0,7));
      if (month) month.values[0] = (month.values[0] ?? 0) + Number(event.snapshotEstimate.value);
    }
    return [...byMonth.values()];
  }
  function eventList(events) {
    if (!events.length) return '<p class="empty">Подтверждённых предстоящих событий в локальном календаре пока нет.</p>';
    const row = event => `<li><time datetime="${escape(event.date)}">${escape(date(event.date))}</time>
      <div><strong>${escape(event.label)}</strong><small>${escape(kinds[event.kind] || event.kind)}
      ${event.status === "default" ? " · Дефолт" : ""}
      ${event.rightsDate ? ` · Реестр · ${escape(date(event.rightsDate))}` : ""}</small></div>
      <span>${event.amount ? `${totalText(event.amount.value,event.amount.currency)} / шт.` : "Сумма неизвестна"}
      ${event.snapshotEstimate ? `<small>Оценка ${totalText(event.snapshotEstimate.value,event.snapshotEstimate.currency)}</small>` : ""}</span></li>`;
    return `<ol class="home-events">${events.slice(0,4).map(row).join("")}</ol>
      ${events.length > 4 ? `<details data-home-details="events"><summary>Ещё ${events.length-4}</summary><ol class="home-events" start="5">${events.slice(4).map(row).join("")}</ol></details>` : ""}`;
  }
  function paidOperations(data, filters, months, account) {
    const allowed = new Set(months.map(item=>item.month));
    const journal = "#invest/operations" + (account ? "/" + encodeURIComponent(account) : "");
    const rows = data.posted.filter(item=>allowed.has(item.date.slice(0,7)) && factKinds(filters).includes(item.kind) &&
      (!item.amount || item.amount.currency === filters.currency)).slice(-20).reverse();
    if (!rows.length) return "";
    return `<details data-home-details="paid-operations"><summary>Последние зачисления</summary><ol class="home-events">${rows.map(row=>
      `<li><time datetime="${escape(row.date)}">${escape(date(row.date))}</time>
      <div><strong>${escape(row.label || row.instrument || "Инструмент")}</strong><small>${escape(kinds[row.kind])}</small></div>
      <span>${row.amount ? totalText(row.amount.value,row.amount.currency) : "Нет суммы"}</span></li>`).join("")}</ol>
      <a href="${escape(journal)}">Открыть журнал операций</a></details>`;
  }
  function render(data, account, settings = {}, error = "", refreshError = "", refreshing = false, goal = "") {
    if (!data) return `<div class="home-activity"><article class="panel home-widget"><h2>Выплаты</h2>
      <p class="note" role="status">${escape(error || "Загружаем выплаты…")}</p></article>${goal}</div>`;
    const currencies = new Set(["RUB"]);
    data.months.forEach(item=>Object.values(item.totals).forEach(amounts=>Object.keys(amounts).forEach(key=>currencies.add(key))));
    data.upcoming.forEach(event=>{if(event.amount) currencies.add(event.amount.currency);});
    const filters = {...settings, currency:currencies.has(settings.currency) ? settings.currency : "RUB",
      currencies:Object.fromEntries([...currencies].sort().map(code=>[code,code])),
      kind:settings.kind || "regular", period:settings.period || "year", group:settings.group || "month"};
    const months = monthsInWindow(data.months,data.today,filters.period);
    const posted = postedRows(months, filters);
    const upcoming = upcomingRows(data,filters.currency,settings.redemptions);
    const estimate = sum(upcoming.flatMap(item=>item.values));
    const calendar = "#invest/payouts" + (account ? "/" + encodeURIComponent(account) : "");
    const job = data.refresh?.state;
    const pending = refreshing || job === "loading";
    const coverage = data.issuerCoverage;
    const checked = coverage?.total ? `Проверены объявления по ${coverage.checked} из ${coverage.total} инструментов.` : "";
    const status = refreshError || (job === "partial" || job === "error" ? "Часть объявлений не удалось обновить. Сохранённые события доступны." : "");
    return `<section class="home-activity" aria-label="События, выплаты и цель">
      ${error ? `<p class="note" role="status">${escape(error)}</p>` : ""}
      <article class="panel home-widget"><header><h2>Ближайшие события</h2><div class="home-actions">
        <button type="button" class="light" id="home-refresh-events"${pending ? " disabled" : ""}>${pending ? "Обновляем…" : "Обновить события"}</button>
        <a href="${escape(calendar)}">Календарь выплат</a></div></header>
        ${status ? `<p class="note" role="status">${escape(status)}</p>` : ""}
        ${checked ? `<p class="note">${checked}</p>` : ""}
        ${eventList(data.upcoming)}</article>
      <div class="home-widget-grid">
        <article class="panel home-widget"><header><h2>Будущие выплаты</h2>
          <div class="home-actions"><label class="home-check"><input type="checkbox" data-home-filter="redemptions" id="home-redemptions"${settings.redemptions ? " checked" : ""}> Включить погашения</label>
          <label class="home-check"><input type="checkbox" data-home-filter="average" id="home-average"${settings.average ? " checked" : ""}> Линия среднего</label></div></header>
          <strong class="home-total">${totalText(estimate,filters.currency)}</strong>
          <p class="note">Объявленные суммы по текущим позициям до ${escape(date(data.futureThrough))}.${estimate == null ? "" : ` В среднем ${totalText(estimate/12,filters.currency)} в месяц.`}</p>
          ${chart(upcoming,filters.currency,["Оценка"],"Будущие выплаты по месяцам",settings.average && estimate != null ? estimate/12 : null)}</article>
        <article class="panel home-widget"><header><h2>Полученные выплаты</h2></header>${controls(filters)}
          <strong class="home-total">${totalText(sum(posted.flatMap(row=>row.values)),filters.currency)}</strong>
          <p class="note">Известные зачисления по ${escape(date(data.through))}.</p>
          ${chart(posted,filters.currency,["Зачислено"],"Полученные выплаты")}${paidOperations(data,filters,months,account)}</article>
        <article class="panel home-widget home-compare"><header><h2>Динамика выплат</h2></header>
          ${comparison(data.months,filters) || '<p class="empty">История выплат пока недоступна.</p>'}</article>
        ${goal}
      </div></section>`;
  }
  return {render};
})();
