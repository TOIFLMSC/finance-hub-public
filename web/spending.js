"use strict";

globalThis.financeSpending = (() => {
  const escape = value => String(value ?? "").replace(/[&<>"']/g, char => ({
    "&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;",
  })[char]);
  const moscow = new Intl.DateTimeFormat("sv-SE", {timeZone:"Europe/Moscow", year:"numeric", month:"2-digit", day:"2-digit"});
  const dateLabel = value => value ? value.slice(0, 10).split("-").reverse().join(".") : "—";
  const number = new Intl.NumberFormat("ru-RU", {maximumFractionDigits:2});
  const captions = {purchase:"Покупка", refund:"Возврат", transfer:"Перевод", income:"Пополнение", cash:"Наличные",
    fee:"Комиссия", interest:"Проценты"};
  const fields = ["start", "end", "account", "currency", "mode", "category", "merchant", "kind", "status", "q", "page"];
  const labels = {spend:"Обзор трат", "spend-analytics":"Аналитика трат", "spend-operations":"Операции"};
  const coverageLabels = {complete:"Период есть в выгрузках по дате операции", partial:"Выгрузки покрывают часть периода",
    unconfirmed:"Охват выгрузок для выбранных условий не подтверждён"};

  function amount(cents, currency) {
    if (cents == null) return "—";
    return `${number.format(cents / 100)} ${currency === "RUB" ? "₽" : escape(currency)}`;
  }

  function filters(hash, remembered = {}, now = new Date()) {
    const today = moscow.format(now);
    const encoded = hash.split("?")[1];
    const result = {start:today.slice(0, 7) + "-01", end:today, currency:"RUB", mode:"all",
      ...(encoded ? {} : remembered), account:"", category:"", merchant:"", kind:"", status:"", q:"", page:"1"};
    if (!encoded && remembered.account) result.account = remembered.account;
    if (encoded) {
      for (const [name, value] of new URLSearchParams(encoded)) if (fields.includes(name)) result[name] = value;
    }
    return result;
  }

  function query(options) {
    return new URLSearchParams(fields.filter(key => key === "account" || options[key]).map(key => [key, options[key] || ""])).toString();
  }

  function link(section, options) {
    const path = {spend:"#spend", "spend-analytics":"#spend/analytics", "spend-operations":"#spend/operations"}[section];
    return path + "?" + query(options);
  }

  function selectOptions(options, selected) {
    return options.map(([value, label]) => `<option value="${escape(value)}"${value === selected ? " selected" : ""}>
      ${escape(label)}</option>`).join("");
  }

  function controls(route, selection, overview) {
    const currencies = new Set([selection.currency, "RUB", ...overview?.options?.currencies || []]);
    const accounts = new Set(overview?.options?.accounts || []);
    const categories = new Set(overview?.options?.categories || []);
    const statuses = new Set(overview?.options?.statuses || []);
    if (selection.account) accounts.add(selection.account);
    if (selection.category) categories.add(selection.category);
    if (selection.status) statuses.add(selection.status);
    return `<details class="filter-drawer"><summary>Фильтры · ${escape(selection.account||"Все карты")} · ${escape(dateLabel(selection.start))} — ${escape(dateLabel(selection.end))} · ${escape(selection.currency)}
      ${[selection.category,selection.merchant,selection.q,captions[selection.kind],selection.status,
      selection.mode==="estimated"?"Оценочные списания":selection.mode==="expenses"?"Расходы и возвраты":""].filter(Boolean).map(v=>" · "+escape(v)).join("")}</summary>
      <form class="filters" id="spending-filters">
      <label>От<input type="date" name="start" value="${escape(selection.start)}" required></label>
      <label>До<input type="date" name="end" value="${escape(selection.end)}" required></label>
      <label>Счёт<select name="account">${selectOptions([["", "Все счета"], ...Array.from(accounts, item => [item, item])], selection.account || "")}</select></label>
      <label>Валюта<select name="currency">${selectOptions(Array.from(currencies, item => [item, item]), selection.currency)}</select></label>
      ${route.section === "spend-operations" ? `<label>Показать<select name="mode">${selectOptions([
        ["all", "Все движения и статусы"], ["expenses", "Проведённые расходы и возвраты"], ["estimated", "Оценочные списания"],
      ], selection.mode)}</select></label>
      <label>Получатель<input type="search" name="q" value="${escape(selection.q)}" maxlength="200"></label>
      <label>Категория<select name="category">${selectOptions([["","Все категории"], ...Array.from(categories,item => [item,item])], selection.category)}</select></label>
      <label>Вид<select name="kind">${selectOptions([["","Все виды"], ["unknown", "Вид не подтверждён"], ...Object.entries(captions)], selection.kind)}</select></label>
      <label>Статус<select name="status">${selectOptions([["","Все статусы"], ...Array.from(statuses,item => [item,item])], selection.status)}</select></label>` : ""}
      <button class="light" type="submit">Применить</button></form></details>`;
  }

  function ranking(title, input, selection, type, fallback = "expenses") {
    const time = type === "bucket";
    const rows = time ? input : input.slice(0, 12);
    const vertical=time&&rows.length>1&&rows.length<=40&&rows.every(row=>row.net!=null&&row.net>=0);
    const gross=input.reduce((sum,row)=>sum+(row.gross||0),0);
    const scale = Math.max(1, ...rows.map(row => Math.abs(time ? row.net : row.gross)));
    return `<article class="panel space ${time?"timeline":"ranking"}"><div class="between"><h2>${title}</h2>${time?"":`<strong>${amount(gross,selection.currency)}</strong>`}</div>${type === "category" && rows.length ? '<p class="note">Доли от всех списаний в выборке.</p>' : ""}${rows.length ? `<div class="${vertical?"daily-bars":"categories"}">
      ${rows.map((row,k) => {
        const compact = time && row.key.length === 7;
        const first = time ? compact ? row.key + "-01" : row.key : selection.start;
        const end = compact ? new Date(Date.UTC(Number(row.key.slice(0, 4)), Number(row.key.slice(5, 7)), 0))
          .toISOString().slice(0, 10) : first;
        const criteria = time ? {start:first < selection.start ? selection.start : first,
          end:end > selection.end ? selection.end : end} : {[type]:row.key};
        const destination = link("spend-operations", {...selection, ...criteria, mode:fallback, page:"1"});
        const shown = time ? row.net : row.gross;
        if(vertical) {
          const tooltip=escape(dateLabel(row.key)+" · "+amount(shown,selection.currency));
          return `<a class="day-bar" href="${escape(destination)}" aria-label="${tooltip}" title="${tooltip}">
            <i data-height="${Math.max(0,shown/scale*95)}" class="${shown===scale?"peak":""}"></i>
            <span>${k%Math.ceil(rows.length/6)===0?escape(row.key.slice(-2)):""}</span></a>`;
        }
        const share = !time && gross>0 ? `<small>${number.format(row.gross/gross*100)}%</small>` : "";
        return `<a class="cat spend-rank" href="${escape(destination)}"><span>${escape(time ? dateLabel(row.key) : row.key)}</span>
          <progress value="${Math.abs(shown)}" max="${time?scale:gross||1}" aria-hidden="true"></progress>
          ${share}<b>${amount(shown, selection.currency)}</b></a>`;
      }).join("")}</div>` : '<p class="empty">Подтверждённых данных для этого графика пока нет.</p>'}</article>`;
  }

  function overviewCards(summary, selection, candidateCount, details) {
    const estimate = summary.estimated;
    const showEstimate = summary.net == null && estimate;
    return `<article class="panel hero"><div class="between"><span class="eyebrow">${showEstimate
      ? "Оценка списаний по дате операции" : "Подтверждённые расходы за вычетом возвратов"}</span>
      <a href="${escape(link(details?"spend":"spend-analytics",selection))}">${details?"Обзор":"Аналитика"} ↗</a></div>
      <strong class="big">${amount(showEstimate ? estimate.gross : summary.net, selection.currency)}</strong>
      ${showEstimate ? '<span class="note">Подтверждённая сумма недоступна. Оценка использует знак суммы и банковскую категорию.</span>' : ""}
      <span class="note">Списания ${amount(summary.gross, selection.currency)} · Возвраты ${amount(summary.refunds, selection.currency)}</span>
      <span class="note">${coverageLabels[summary.coverage.state]}${summary.unconfirmed
        ? ` · Без подтверждённого вида, даты или связи: ${summary.unconfirmed}` : ""}</span>
      <a class="note" href="#subscriptions">Подписки → Серий в очереди: ${candidateCount}</a></article>`;
  }

  function comparison(point, currency) {
    if (!point) return '<p class="note space">Для сравнения периодов нужен сопоставимый охват подтверждённых операций.</p>';
    return `<article class="comparison"><h2>Сопоставимый период</h2><p>По ${dateLabel(point.currentEnd)} ·
      ${amount(point.currentNet, currency)}. С ${dateLabel(point.start)} по ${dateLabel(point.end)} · ${amount(point.net, currency)}.</p>
      <p class="note">Изменение ${point.currentNet > point.net ? "+" : ""}${amount(point.currentNet - point.net, currency)}.</p></article>`;
  }

  function journal(data, selection, coverage) {
    const page = Number(selection.page || 1);
    const pages = Math.max(1, Math.ceil(data.total / data.limit));
    const label = [selection.category, selection.merchant, selection.q].filter(Boolean).map(escape).join(" · ");
    let previous="";
    return `<article class="panel journal"><div class="between"><h2>Журнал операций</h2><span>${data.total} записей</span>
        ${data.rows.length ? '<input type="search" id="spend-search" placeholder="Поиск на странице" aria-label="Поиск на странице операций">' : ""}</div>
      ${coverage ? `<p class="note">${coverageLabels[coverage.state]}</p>` : ""}
      ${label ? `<p class="note">${label} <a href="${escape(link("spend-operations", {...selection, category:"", merchant:"", q:"", page:"1"}))}">Снять фильтр</a></p>` : ""}
      ${data.rows.length ? data.rows.map(row=>{
        const posted=selection.mode!=="estimated"&&row.posted;
        const day=dateLabel(posted||row.occurred);
        const group=day===previous?"":`<h3>${escape(day)}</h3>`;
        previous=day;
        return `${group}<button class="movement" type="button" data-spend-operation="${escape(row.id)}">
          <span class="movement-label"><i class="symbol" aria-hidden="true">${row.cents>0?"↙":"↗"}</i>${escape(row.merchant)}<small>${escape(row.category||"Без категории")} · ${escape(row.account)} · ${captions[row.kind]||"—"}</small></span>
          <span class="${row.cents>0?"positive":""}">${row.cents>0?"+":""}${amount(row.cents,row.currency)}
          <small>${escape(row.status)}${posted?"":" · Дата операции"}</small></span></button>`;
      }).join("") : `<p class="empty">${coverage?.state === "complete"
          ? "За выбранный период записей нет." : "В загруженных данных подходящих записей нет."}</p>`}
      <p class="empty" hidden>На этой странице совпадений нет.</p>
      <div class="pager">${page > 1 ? `<a class="light" href="${escape(link("spend-operations", {...selection, page:page - 1}))}">Назад</a>` : ""}
      <small>${page} / ${pages}</small>${page < pages ? `<a class="light" href="${escape(link("spend-operations", {...selection, page:page + 1}))}">Далее</a>` : ""}</div></article>`;
  }

  function render(route, state, candidateCount) {
    const {selection, summary, operations, error} = state;
    const header = `<div class="section-head"><h1>${labels[route.section]}</h1></div>` + controls(route, selection, summary);
    if (error) return header + `<p class="note" role="status">${escape(error)}</p>`;
    const waiting = '<p class="note" role="status">Загружаем историю…</p>';
    if (route.section === "spend-operations") return header + (operations ? journal(operations, selection, summary?.coverage) : waiting);
    if (!summary) return header + waiting;
    const details = route.section === "spend-analytics";
    const estimate = summary.estimated;
    return header + `<div class="spend-layout ${details?"by-merchant":""}"><div class="spend-primary">` + overviewCards(summary, selection, candidateCount, details) + comparison(summary.comparison, selection.currency)
      + (summary.net != null ? ranking("Динамика", summary.buckets, selection, "bucket")
        + "</div>" + ranking("Категории", summary.categories, selection, "category")
        + (details ? ranking("Получатели", summary.merchants, selection, "merchant") : "") : "</div>")
      + (estimate ? `${summary.net != null ? `<article class="panel space"><h2>Оценка списаний по дате операции</h2>
        <p>${amount(estimate.gross, selection.currency)} · ${estimate.count} операций</p>
        <p class="note">В CSV для этих строк не указаны дата проведения или вид движения. Оценка использует знак суммы и банковскую категорию.</p></article>` : ""}
        ${ranking("Динамика оценочных списаний", estimate.buckets, selection, "bucket", "estimated")}
        ${ranking("Категории в оценке списаний", estimate.categories, selection, "category", "estimated")}
        ${details ? ranking("Получатели в оценке списаний", estimate.merchants, selection, "merchant", "estimated") : ""}` : "") + "</div>";
  }

  function refundOptions(row, selectedValue = null, selectedLabel = null) {
    const describe = item => `${dateLabel(item.posted)} · ${item.merchant} · ${amount(-item.cents, item.currency)}`;
    const options = [["", "Без связи"], ...row.refundCandidates.map(item => [String(item.id), describe(item)])];
    const active = row.refundOf == null ? "" : String(row.refundOf);
    if (!options.some(item => item[0] === active)) options.push([active, row.validRefund && row.refundTarget
      ? describe(row.refundTarget) : "Текущая связь требует проверки"]);
    if (selectedValue && selectedLabel && !options.some(item => item[0] === selectedValue)) options.push([selectedValue, selectedLabel]);
    return selectOptions(options, selectedValue ?? active);
  }

  function operationDetails(row) {
    return `<h2 id="dialog-title">${escape(row.merchant)}</h2><p class="sub">${escape(row.account)} · ${amount(row.cents, row.currency)}</p>
      <dl class="invest-facts"><div><dt>Дата операции</dt><dd>${dateLabel(row.occurred)}</dd></div>
      <div><dt>Дата проведения</dt><dd>${dateLabel(row.posted)}</dd></div><div><dt>Вид и статус</dt><dd>${captions[row.kind] || "—"} · ${escape(row.status)}</dd></div>
      <div><dt>Категория банка</dt><dd>${escape(row.bankCategory || "—")}</dd></div>
      <div><dt>Категория в кабинете</dt><dd>${escape(row.bankCustomCategory || "—")}</dd></div></dl>
      ${row.refundTarget ? `<button class="link space" type="button" data-spend-operation="${row.refundTarget.id}">Открыть связанную покупку</button>` : ""}
      <form id="spending-edit" class="space"><label>Категория в Finance Hub<input type="text" name="category" maxlength="120"
        value="${escape(row.localCategory || "")}" placeholder="${escape(row.category || "Без категории")}"></label>
        ${row.kind === "refund" ? `<div class="actions space"><label>Поиск покупки<input type="search" id="spending-refund-search" maxlength="160"></label>
          <button class="light" type="button" id="spending-refund-find">Найти</button></div>
          <label>Связанная покупка<select name="refundOf">${refundOptions(row)}</select></label>` : ""}
        <div class="actions"><button class="light" type="submit">Сохранить</button></div><p class="note" id="spending-edit-status" role="status"></p></form>`;
  }

  return {filters, link, query, render, operationDetails, refundOptions};
})();
