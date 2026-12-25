"use strict";

globalThis.financeJournal = (() => {
  const escape = value => String(value ?? "").replace(/[&<>"']/g, character => ({
    "&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;",
  })[character]);
  const journalMoney=new Intl.NumberFormat("ru-RU",{maximumFractionDigits:9,signDisplay:"exceptZero"});
  const paymentLabel=money=>money?.value!=null && Number.isFinite(Number(money.value)) && money.currency
    ? journalMoney.format(money.value)+" "+(money.currency==="RUB"?"₽":escape(money.currency)) : "—";
  const displayMoney = value => value?.currency ? `${escape(value.value)} ${escape(value.currency)}` : "—";
  const mosDay = new Intl.DateTimeFormat("sv-SE", {year:"numeric", month:"2-digit", day:"2-digit", timeZone:"Europe/Moscow"});
  const time = new Intl.DateTimeFormat("ru-RU", {dateStyle:"short", timeStyle:"short", timeZone:"Europe/Moscow"});
  const displayDate = value => value && Number.isFinite(Date.parse(value)) ? escape(time.format(new Date(value))) : "—";
  const states = {
    OPERATION_STATE_EXECUTED:"Исполнено", OPERATION_STATE_PROGRESS:"В процессе", OPERATION_STATE_CANCELED:"Отменено",
    OPERATION_STATE_UNSPECIFIED:"Не подтверждено",
  };
  const types = {
    OPERATION_TYPE_BUY:"Покупка", OPERATION_TYPE_SELL:"Продажа", OPERATION_TYPE_BROKER_FEE:"Комиссия брокера",
    OPERATION_TYPE_SERVICE_FEE:"Комиссия за обслуживание", OPERATION_TYPE_DIVIDEND:"Дивиденды",
    OPERATION_TYPE_COUPON:"Купон", OPERATION_TYPE_INPUT:"Пополнение", OPERATION_TYPE_OUTPUT:"Вывод",
  };
  const jobs = {
    loading:"Загружаем данные…", ready:"Получение завершено", pending:"Банк ещё формирует отчёт",
    partial:"Получена часть данных", error:"Получение не завершилось", empty:"Доступные счета не найдены",
  };
  const failureLabels = {
    repeated_cursor:"Банк повторил курсор", unreconciled_operations:"Банк вернул отличающийся набор операций",
    report_pending:"Отчёт ещё формируется", report_page_mismatch:"Банк вернул несовпадающие страницы",
    report_item_count_mismatch:"Число строк отчёта расходится с данными банка",
    account_not_available:"Этот счёт недоступен для чтения", disconnected:"Подключите ключ Т‑Инвестиций",
    rate_limit:"Банк ограничил частоту запросов", opening_date_unknown:"Банк не указал дату открытия счёта",
    closing_date_unknown:"Банк не указал дату закрытия счёта",
  };
  const jobText = job => jobs[job?.state] || "";

  function defaultFilters(date = new Date()) {
    const today = mosDay.format(date);
    return {from:today.slice(0, 7) + "-01", to:today, account:"", instrument:"", kind:"", state:"", page:"1"};
  }

  function query(filters, keys = ["from","to","account","instrument","kind","state","page"]) {
    return keys.filter(key => filters[key]).map(key => encodeURIComponent(key) + "=" +
      encodeURIComponent(filters[key])).join("&");
  }

  function options(items, active, fallback) {
    return `<option value="">${fallback}</option>` + items.map(([value, caption]) =>
      `<option value="${escape(value)}"${value === active ? " selected" : ""}>${escape(caption)}</option>`).join("");
  }

  function renderJournal({accounts, filters, journal, report, requestError}) {
    const rows = journal?.rows || [];
    const coverage = journal?.coverage || [];
    const matchingCoverage = filters.account ? coverage.filter(window => window.account === filters.account) : coverage;
    const dataState = journal?.refresh?.state;
    const busy = dataState === "loading";
    const reportBusy = report?.refresh?.state === "loading";
    const reportState = report?.state === "pending" ? "Проверить готовность" : "Запросить отчёт";
    const pages = Math.max(1, Math.ceil((journal?.total || 0) / (journal?.limit || 50)));
    const active = Number(filters.page || 1);
    return `<h1>Журнал операций</h1>
      <details class="filter-drawer"><summary>Фильтры · ${escape(filters.from)} — ${escape(filters.to)}
      ${filters.account?" · "+escape(accounts.find(a=>a.id===filters.account)?.name||"Выбранный счёт"):" · Все счета"}
      ${[filters.instrument,types[filters.kind],states[filters.state]].filter(Boolean).map(v=>" · "+escape(v)).join("")}</summary>
      <form id="invest-journal-filters" class="filters invest-journal-filters">
        <label>Счёт<select name="account">${options(accounts.map(a => [a.id, a.name]), filters.account, "Все счета")}</select></label>
        <label>От<input name="from" type="date" required value="${escape(filters.from)}"></label>
        <label>До<input name="to" type="date" required value="${escape(filters.to)}"></label>
        <label>Актив<input name="instrument" maxlength="160" value="${escape(filters.instrument)}" placeholder="UID или FIGI"></label>
        <label>Тип<select name="kind">${options(Object.entries(types), filters.kind, "Все типы")}</select></label>
        <label>Статус<select name="state">${options(Object.entries(states), filters.state, "Все статусы")}</select></label>
        <button class="light" type="submit">Применить</button>
      </form></details>
      <div class="actions">
        <button class="light" type="button" id="invest-journal-refresh"${busy ? " disabled" : ""}>Загрузить журнал</button>
        <a class="cta" href="/api/invest/operations.csv?${escape(query(filters, ["from","to","account","instrument","kind","state"]))}">Экспорт CSV</a>
      </div>
      <p class="note" role="status">${escape(requestError || jobText(journal?.refresh))}
      ${journal?.refresh?.reason ? ` · ${escape(failureLabels[journal.refresh.reason] || "Проверьте доступ к источнику")}` : ""}</p>
      <p class="note">${matchingCoverage.length ? `Подтверждённых диапазонов: ${matchingCoverage.length}` : "Подтверждённый охват пока отсутствует"}</p>
      ${matchingCoverage.length ? `<details class="invest-coverage"><summary>Подтверждённые диапазоны</summary><ul>
        ${matchingCoverage.map(window => `<li>${escape(accounts.find(a => a.id === window.account)?.name || "Счёт")} ·
          ${displayDate(window.start)} – ${displayDate(window.end)} МСК</li>`).join("")}</ul></details>` : ""}
      ${renderRows(rows, Boolean(journal), accounts)}
      <div class="pager"><button type="button" class="light" data-invest-page="${active - 1}"${active <= 1 ? " disabled" : ""}>Назад</button>
        <span>${active} / ${pages}</span><button type="button" class="light" data-invest-page="${active + 1}"${active >= pages ? " disabled" : ""}>Далее</button></div>
      <section class="panel space"><h3>Брокерский отчёт</h3>
      <p class="note">${filters.account ? "Период до 31 дня в пределах одного календарного года." : "Выберите один счёт, чтобы запросить отчёт."}</p>
      ${filters.account ? `<button class="light space" type="button" id="invest-report-request"${reportBusy ? " disabled" : ""}>${reportState}</button>` : ""}
      <p class="note" role="status">${escape(jobText(report?.refresh) || jobText(report))}
        ${report?.reason && report.state === "error" ? ` · ${escape(failureLabels[report.reason] || "Банк не предоставил готовый отчёт")}` : ""}
        ${report?.state !== "ready" && report?.rows?.length ? ` · Строк в последнем готовом отчёте: ${report.rows.length}` : ""}
        ${report?.state === "ready" ? ` · Строк: ${report.rows.length}` : ""}</p></section>`;
  }

  function operationDetails(row, accounts) {
    const title=types[row.type]||row.name||row.type||"Операция";
    const fields=[
      ["Счёт",escape(accounts.find(a=>a.id===row.account)?.name||row.account||"—")],
      ["Дата и время МСК",displayDate(row.date)],["Статус",escape(states[row.state]||row.state)],
      ["Инструмент",escape(row.ticker||row.figi||row.instrumentUid||"—")],
      ["Количество",escape(row.quantity??"—")],["Цена",displayMoney(row.price)],
      ["Комиссия",displayMoney(row.commission)],["Сумма",displayMoney(row.payment)]
    ];
    return `<h2 id="dialog-title">${escape(title)}</h2><p>${escape(row.name)} ${escape(row.description)}</p>
      <dl class="invest-facts">${fields.map(([key,v])=>`<div><dt>${key}</dt><dd>${v}</dd></div>`).join("")}</dl>
      ${row.commissionDuplicate?"<p>Комиссия также указана в родительской операции</p>":""}`;
  }

  function renderRows(rows, loaded, accounts) {
    if (!rows.length) return `<p class="empty">${loaded ? "По выбранным фильтрам операций нет." : "Читаем журнал…"}</p>`;
    let previous="";
    return `<section class="panel journal"><div class="between"><h2>Сделки и начисления</h2>
      <input id="journal-search" type="search" placeholder="Название или тикер" aria-label="Поиск на странице журнала"></div>
      ${rows.map((row,index)=>{
        const stamp=displayDate(row.date);
        const day=stamp.split(",")[0];
        const group=day===previous?"":`<h3>${day} · МСК</h3>`;
        previous=day;
        const account=accounts.find(a=>a.id===row.account)?.name||row.account;
        const indexText=[row.name,row.ticker,row.figi,row.instrumentUid,account].filter(Boolean).join(" ");
        return `${group}<button type="button" class="movement" data-journal-item="${index}" data-search="${escape(indexText)}">
          <span class="movement-label"><i class="symbol" aria-hidden="true">${Number(row.payment?.value)>0?"↙":Number(row.payment?.value)<0?"↗":"·"}</i>${escape(row.ticker||row.instrumentUid||row.name||"—")}
          <small>${escape(types[row.type]||row.name||row.type)} · ${stamp.split(",")[1]||"—"}${account?" · "+escape(account):""}
          ${row.commissionDuplicate?" · Комиссия также указана в родительской операции":""}</small></span>
          <span class="${Number(row.payment?.value)>0?"credit":""}">${paymentLabel(row.payment)}<small>${escape(states[row.state]||row.state)}</small></span></button>`;
      }).join("")}
      <p class="empty" hidden>На этой странице совпадений нет.</p></section>`;
  }

  function renderMarket(data) {
    const prices = data.candles || [], events = data.events || [];
    const last = prices.at(-1);
    return `<h3>Рыночные данные</h3>
      <p class="note" role="status">${escape(jobText(data.refresh))}
        ${last ? ` · Последнее закрытие ${escape(last.close)} ${last.unit === "points" ? "п." : escape(last.currency || "")}
           (${displayDate(last.time)} МСК)` : " · Закрытая свеча пока недоступна"}</p>
      ${events.length ? `<ul>${events.map(event => `<li>${displayDate(event.time)} ·
        ${event.kind === "coupon" ? "Купон" : "Дивиденд"} · ${event.status === "canceled" ? "Отменено" : displayMoney(event.amount)}</li>`).join("")}</ul>` : ""}`;
  }

  return {defaultFilters, query, renderJournal, renderMarket, operationDetails};
})();
