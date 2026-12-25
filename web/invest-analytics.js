"use strict";

globalThis.financeAnalytics = (() => {
  const escape = value => String(value ?? "").replace(/[&<>"']/g, mark => ({
    "&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;",
  })[mark]);
  const decimal = new Intl.NumberFormat("ru-RU", {maximumFractionDigits:2});
  const dateText = new Intl.DateTimeFormat("ru-RU", {dateStyle:"medium", timeZone:"UTC"});
  const dayText = value => value && Number.isFinite(Date.parse(value)) ? dateText.format(new Date(value)) : "—";
  const number = (value, unit) => value == null ? "—" : `${decimal.format(Number(value))} ${escape(unit)}`;
  const rub = value => number(value, "₽");
  const reason = code => ({
    journal_coverage_missing:"Журнал не покрывает расчётный период", missing_quote:"Нет цены закрытия",
    missing_fx:"Нет курса ЦБ", missing_bond_terms:"Нет номинала или НКД на дату",
    unclassified_operation:"В журнале есть операция с неподтверждённым влиянием на портфель",
    securities_in_transit:"Бумаги переводятся между счетами", cash_in_transit:"Деньги переводятся между счетами",
    no_account_in_period:"Нет открытых счетов на дату",
    incomplete_valuation:"В периоде есть пропуски оценки", unverified_flow:"Не подтверждена стоимость денежного потока",
    cash_flow_boundary_unknown:"Нет оценок до и после движения капитала", no_root:"Нет действительного значения",
    multiple_roots:"У расчёта несколько решений", invalid_return_base:"База для расчёта неположительная",
    benchmark_unavailable:"Нет сопоставимых данных индекса", benchmark_flow_unpriced:"Нет значения индекса в день движения капитала",
    opening_date_unknown:"Банк не указал дату открытия счёта", disconnected:"Подключите ключ Т‑Инвестиций",
    account_not_available:"Счёт недоступен для чтения", rate_limit:"Источник ограничил число запросов",
    currency_trade_unverified:"Нужна вторая валюта сделки из справочника", unsupported_trade_units:"В истории есть неподдерживаемая сделка",
  })[code] || "Недостаточно подтверждённых данных";
  const kinds = {dividend:"Дивиденды", coupon:"Купоны", amortization:"Амортизация", redemption:"Погашение", tax:"Налог"};
  const jobLabels = {loading:"Подготавливаем историю…", ready:"Данные источников обновлены", partial:"Получена часть данных",
    error:"Обновление данных не завершилось", busy:"Очередь загрузки занята"};
  const query = filters => globalThis.financeJournal.query(filters, ["from","to","account"]);

  function defaultFilters(now = new Date(), duration = "month") {
    const yesterday = new Date(now.getTime() - 86400000);
    const {from, to} = globalThis.financeJournal.defaultFilters(yesterday);
    const last = new Date(`${to}T00:00:00Z`);
    const quarter = new Date(Date.UTC(last.getUTCFullYear(), last.getUTCMonth() - 2, 1)).toISOString().slice(0, 10);
    const start = duration === "quarter" ? quarter : duration === "year" ? to.slice(0, 4) + "-01-01" : from;
    return {from:start, to, account:""};
  }

  function paymentRows(rows, accounts, announced = false) {
    const regular = {dividend:"Дивидендная бумага",coupon:"Облигация",amortization:"Облигация",redemption:"Облигация"};
    return rows.map(row => `<tr><td>${dayText(row.date)}</td><td>${escape(kinds[row.kind] || "Выплата")}</td>
      <td><button type="button" data-row-details class="link">${escape(row.label || row.ticker || regular[row.kind] || "Инструмент")}</button>${!row.label&&!row.ticker&&row.instrument?
        ` <details><summary>Код бумаги</summary><code>${escape(row.instrument)}</code></details>`:""}</td><td>${announced
        ? `${row.status === "canceled" ? "Отменено" : row.status === "default" ? "Дефолт" : "Объявлено"}${
          row.rightsDate || (row.kind === "dividend" && row.sourceTime)
            ? `<br><small>Дата реестра ${dayText(row.rightsDate || row.sourceTime)}</small>` : ""}`
        : `<a href="#invest/operations/${escape(encodeURIComponent(row.account))}">${escape(accounts.find(account =>
          account.id === row.account)?.name || "Журнал")}</a>`}</td>
      <td>${number(row.amount?.value, row.amount?.currency)}</td>${announced ? `<td>${row.estimate
        ? number(row.estimate.value, row.estimate.currency) : "—"}</td>` : ""}</tr>`).join("");
  }

  function payouts(data, accounts, kind, selected) {
    const active=selected==="future"&&!data.activity?"posted":selected;
    const panels=[["future","Предстоят"],["posted","Получено"],["announced","Объявления"]];
    const posted = kind ? data.posted.filter(row => row.kind === kind) : data.posted;
    const announced = kind ? data.announced.filter(row => row.kind === kind) : data.announced;
    const future=(data.activity?.upcoming||[]).filter(row=>!kind||row.kind===kind)
      .map(row=>({...row,estimate:row.snapshotEstimate}));
    const coverage=data.activity?.issuerCoverage;
    const filteredTotals=Map.groupBy(posted.filter(row=>row.amount),row=>row.amount.currency);
    return `<div class="payout-switch"><div class="periods">${panels.map(([key,title])=>
      `<button id="payment-${key}" data-payout-panel="${key}" aria-pressed="${key===active}"
        ${key==="future"&&!data.activity?"disabled":""}>${title}</button>`).join("")}</div><label>Вид выплаты <select id="analytics-payout-kind"><option value="">Все виды</option>${Object.entries(kinds).map(([key, label]) =>
      `<option value="${key}"${key === kind ? " selected" : ""}>${label}</option>`).join("")}</select></label></div>
      <article class="panel space"${active==="posted"?"":" hidden"}><h3>Фактически зачислено</h3>
      ${data.postedCoverage !== "complete" ? `<p class="note">${data.postedCoverage === "partial"
        ? "Журнал покрывает часть периода. Показаны найденные зачисления." : "Покрытие журнала за период не подтверждено."}</p>` : ""}
      <div class="analytics-totals">${kind?[...filteredTotals].map(([currency,rows])=>
        `<span>${escape(kinds[kind])} <strong>${number(rows.reduce((sum,row)=>sum+Number(row.amount.value),0),currency)}</strong></span>`).join(""):
      Object.entries(data.regularTotals).map(([currency, value]) =>
        `<span>Дивиденды и купоны <strong>${number(value, currency)}</strong></span>`).join("")}
      ${!kind?Object.entries(data.taxTotals).map(([currency, value]) =>
        `<span>Удержанные налоги <strong>${number(value, currency)}</strong></span>`).join(""):""}</div>
      ${posted.length || data.postedCoverage === "complete" ? paymentTable(posted, accounts, false) : ""}</article>
      <article class="panel space"${active==="announced"?"":" hidden"}><h3>Объявления за выбранный период</h3><p class="note">Период задан по дате выплаты. Дата публикации недоступна. Оценка по счёту учитывает количество бумаг по журналу на дату реестра. Налог по объявлению не рассчитан.</p>
      ${data.historicalRefresh?`<button type="button" class="light" id="invest-payout-history-refresh"
        ${data.historicalRefresh.state==="loading"?"disabled":""}>Загрузить объявления за период</button>
        ${jobLabels[data.historicalRefresh.state]?`<p class="note" role="status">${escape(jobLabels[data.historicalRefresh.state])}${data.historicalRefresh.reason?" · "+escape(reason(data.historicalRefresh.reason)):""}</p>`:""}`:""}
      ${paymentTable(announced, accounts, true)}</article>
      ${data.activity?`<article class="panel space"${active==="future"?"":" hidden"}><h3>Предстоящие выплаты</h3>
      <p class="note">${coverage?.checked?`Проверено ${coverage.checked} из ${coverage.total} инструментов · до ${dayText(data.activity.futureThrough)}`:
        "Календарь ещё не загружен. Нажмите «Обновить выплаты»."} Оценка будущих зачислений использует текущие позиции.</p>
      ${future.length?paymentTable(future, accounts, true, true):coverage?.checked?'<p class="empty">В выбранном виде пока нет объявлений.</p>':""}</article>`:""}`;
  }

  function paymentTable(rows, accounts, announced, future=false) {
    if (!rows.length) return '<p class="empty">За выбранный период записей нет.</p>';
    return `<div class="analytics-scroll"><table><thead><tr><th>${future?"Плановая дата выплаты":announced?"Дата выплаты по объявлению":"Дата зачисления"}</th><th>Вид</th><th>Инструмент</th>
      <th>${announced ? "Событие" : "Портфель"}</th><th>${announced ? "На бумагу" : "Сумма"}</th>${announced ? "<th>Оценка по счёту</th>" : ""}</tr></thead><tbody>
      ${paymentRows(rows, accounts, announced)}</tbody></table></div>`;
  }

  function metric(title, value, unit, error) {
    return `<div><h3>${title}</h3><strong>${number(value, unit)}</strong>
      ${error ? `<p class="note">${escape(reason(error))}</p>` : ""}</div>`;
  }

  function flowChart(flows) {
    const byDay = new Map();
    for (const flow of flows) {
      const previous = byDay.get(flow.date) ?? 0;
      byDay.set(flow.date, (byDay.has(flow.date) && byDay.get(flow.date) === null) || flow.amount === null
        ? null : previous + Number(flow.amount));
    }
    const largest = Math.max(1, ...Array.from(byDay.values(), value => Math.abs(value)));
    return `<h3>Чистые внешние потоки</h3>${byDay.size ? `<ul class="analytics-list">
      ${Array.from(byDay, ([date, value]) => `<li><span>${dayText(date)}</span><b>${value === null
        ? "Сумма не подтверждена" : rub(value)}</b>${value === null ? "" : `<meter min="0" max="${largest}"
        value="${Math.abs(value)}" aria-label="${value < 0 ? "Вывод" : "Ввод"}"></meter>`}</li>`).join("")}</ul>`
      : '<p class="note">Внешние движения капитала не найдены в загруженных данных.</p>'}`;
  }

  function structureChart(composition, instruments, mode) {
    if (!composition.length) return '<p class="empty">Нет подтверждённой оценки состава на дату.</p>';
    const kinds = {share:"Акции", bond:"Облигации", etf:"Фонды", cash:"Денежные остатки"};
    const groups = new Map();
    for (const row of composition) {
      let key = row.instrument ? instruments[row.instrument] || row.instrument : `Деньги · ${row.currency}`;
      if (mode === "kind") key = kinds[row.kind] || "Прочие активы";
      if (mode === "currency") key = row.currency || "Валюта не определена";
      if (mode === "sector") key = row.kind === "cash" ? "Денежные остатки" : row.sector || "Сектор не определён";
      groups.set(key, (groups.get(key) || 0) + Number(row.value));
    }
    const sizes = Array.from(groups.values()).reduce((total, value) => total + Math.abs(value), 0);
    const captions = {instrument:"Позиции",kind:"Классы",currency:"Валюты",sector:"Секторы"};
    return `<label>Разрез структуры <select id="analytics-structure">${Object.entries(captions).map(([key, caption]) =>
      `<option value="${key}"${key === mode ? " selected" : ""}>${caption}</option>`).join("")}</select></label>
      <p class="note">Доли рассчитаны от суммарной абсолютной стоимости групп.</p><ul class="analytics-list">
      ${Array.from(groups).sort((a, b) => Math.abs(b[1]) - Math.abs(a[1])).map(([label, value]) =>
        `<li><span>${escape(label)}</span><b>${rub(value)}</b>${sizes ? `<meter min="0" max="100"
        value="${100 * Math.abs(value) / sizes}" aria-label="Доля в структуре"></meter>` : ""}</li>`).join("")}</ul>`;
  }

  function performance(data, accounts, pane, structure) {
    const {series, benchmark, returns, composition, realized, incompleteBasis, instruments, flows} = data;
    const gaps = new Map();
    for (const point of series.points) if (point.reason) gaps.set(point.reason, (gaps.get(point.reason) || 0) + 1);
    const end = series.points.at(-1);
    const tabs = [["value", "Стоимость"], ["returns", "Доходность"], ["structure", "Структура"]];
    const tabList = `<div class="actions space" role="group" aria-label="Показатели портфеля">${tabs.map(([key, name]) =>
      `<button class="light" type="button" data-analytics-pane="${key}" aria-pressed="${pane === key}">${name}</button>`).join("")}</div>`;
    return `${tabList}<article class="panel space"${pane !== "value" ? " hidden" : ""}><h3>Стоимость портфеля</h3>
      <div class="analytics-totals"><span>На ${dayText(end?.date)} <strong>${rub(end?.value)}</strong></span>
        ${series.firstReliable ? `<span>Первая подтверждённая оценка ${dayText(series.firstReliable)}</span>` : ""}</div>
      ${series.firstReliable ? `<figure class="analytics-figure">
        <canvas id="analytics-chart" width="900" height="248" role="img" aria-label="Дневная стоимость портфеля и ориентир MCFTR в рублях. Значения доступны под графиком."></canvas>
        <figcaption><span>Стоимость портфеля</span><span>MCFTR с теми же денежными потоками</span></figcaption>
        <label for="analytics-day">Дата на графике</label>
        <input id="analytics-day" type="range" min="0" max="${series.points.length - 1}" value="${series.points.length - 1}">
        <output id="analytics-value" for="analytics-day" aria-live="polite"></output></figure>` : ""}
      ${gaps.size ? `<ul class="note">${Array.from(gaps, ([code, count]) => `<li>${escape(reason(code))} · ${count} дн.</li>`).join("")}</ul>` : ""}
      ${benchmark.reason ? `<p class="note">MCFTR · ${escape(reason(benchmark.reason))}</p>` : ""}</article>
      <article class="panel space"${pane !== "returns" ? " hidden" : ""}><h3>Доходность</h3><div class="analytics-metrics">
        ${metric("Прибыль", returns.profit, "₽", returns.profitReason)}
        ${metric("XIRR · годовая", returns.xirr.value, "%", returns.xirr.reason)}
        ${metric("TWR · за период", returns.twr.value, "%", returns.twr.reason)}</div>${flowChart(flows)}</article>
      <article class="panel space"${pane !== "structure" ? " hidden" : ""}><h3>Состав на конец периода</h3>
        ${structureChart(composition, instruments, structure)}</article>
      <article class="panel space"${pane !== "returns" ? " hidden" : ""}><h3>Реализованный результат по FIFO</h3>
        ${incompleteBasis.length ? '<p class="note">У части сделок не подтверждена себестоимость.</p>' : ""}
        ${realized.length ? `<ul class="analytics-list">${realized.map(row => `<li><span>${dayText(row.date)} ·
          ${escape(accounts.find(account => account.id === row.account)?.name || "Счёт")} ·
          ${escape(instruments[row.instrument] || row.instrument)}</span><b>${rub(row.value)}</b></li>`).join("")}</ul>`
        : '<p class="empty">Нет закрытий позиций с подтверждённым результатом.</p>'}</article>`;
  }

  function render(state) {
    const {overview, route, analyticsFilters:filters, analytics, analyticsError,
      analyticsPane = "value", analyticsStructure = "instrument", payoutKind = ""} = state;
    const accounts = overview?.accounts || [];
    const payoutPage = route.analytic === "payouts";
    const scope = route.account ? "/" + escape(encodeURIComponent(route.account)) : "";
    const refresh = analytics?.refresh;
    const preset=state.payoutPeriod||"range";
    return `<h1>${payoutPage ? "Выплаты" : "Историческая аналитика"}</h1>
      <form id="invest-analytics-filters" class="filters invest-journal-filters">
        <label>Портфель<select name="account"${payoutPage?' id="payout-account"':""}><option value="">Все портфели</option>${accounts.map(account =>
          `<option value="${escape(account.id)}"${account.id === route.account ? " selected" : ""}>${escape(account.name)}</option>`).join("")}</select></label>
        ${payoutPage?`<label>Период<select id="payout-period">${Object.entries({range:"Выбранный диапазон",month:"Текущий месяц",quarter:"3 месяца",year:"С начала года",custom:"Свой период…"}).map(([key,label])=>
          `<option value="${key}"${key===preset?" selected":""}>${label}</option>`).join("")}</select></label>`:""}
        ${!payoutPage||preset==="custom"?`
        <label>От<input type="date" name="from" value="${escape(filters.from)}" required></label>
        <label>До<input type="date" name="to" value="${escape(filters.to)}" required></label>
        <button class="light" type="submit">Применить</button>`:""}</form>
      <div class="actions"><button class="light" type="button" id="invest-analytics-refresh"${refresh?.state === "loading" ? " disabled" : ""}>${payoutPage?"Обновить выплаты":"Обновить данные периода"}</button>
        <a class="invest-back" href="#invest/operations${scope}">Открыть журнал</a>
        <a class="invest-back" href="#invest/${payoutPage ? "analytics" : "payouts"}${scope}">${payoutPage ? "Аналитика" : "Календарь выплат"}</a></div>
      ${payoutPage?`<p class="note">История ${dayText(filters.from)} — ${dayText(filters.to)}</p>`:`<div class="actions space" role="group" aria-label="Быстрый выбор периода">
        <button class="light" type="button" data-analytics-period="month">Месяц</button>
        <button class="light" type="button" data-analytics-period="quarter">Три месяца</button>
        <button class="light" type="button" data-analytics-period="year">С начала года</button></div>`}
      ${analyticsError || jobLabels[refresh?.state] ? `<p class="note" role="status">${escape(analyticsError || jobLabels[refresh.state])}
        ${refresh?.reason ? ` · ${escape(reason(refresh.reason))}` : ""}</p>` : ""}
      ${analytics ? payoutPage ? payouts(analytics, accounts, payoutKind, state.payoutPanel||"future") : performance(analytics, accounts, analyticsPane, analyticsStructure)
        : analyticsError ? "" : '<p class="note">Читаем историю…</p>'}`;
  }

  function draw(view, data, selectedDate, onSelect) {
    const canvas = view.querySelector("#analytics-chart");
    if (!canvas) return;
    const points = data.series.points;
    const benchmark = new Map(data.benchmark.points.map(point => [point.date, point.value]));
    const values = [...points.map(point => point.value), ...benchmark.values()].filter(value => value != null).map(Number);
    if (!values.length) return;
    const min = Math.min(...values), span = Math.max(1, Math.max(...values) - min);
    const context = canvas.getContext("2d");
    if (!context) return;
    const left = 16, top = 12, height = canvas.height - top * 2;
    const x = index => left + (canvas.width - 2 * left) * index / Math.max(1, points.length - 1);
    const y = value => top + height * (1 - (Number(value) - min) / span);
    const range = view.querySelector("#analytics-day"), output = view.querySelector("#analytics-value");
    const selected = points.findIndex(point => point.date === selectedDate);
    if (selected >= 0) range.value = selected;

    function line(select, color, dash) {
      let previous = false;
      context.beginPath();
      context.strokeStyle = color;
      context.lineWidth = 3;
      context.setLineDash(dash);
      for (const [index, point] of points.entries()) {
        const value = select(point);
        if (value == null) {
          previous = false;
          continue;
        }
        if (previous) context.lineTo(x(index), y(value));
        else {
          context.moveTo(x(index), y(value));
          context.lineTo(x(index) + 1, y(value));
        }
        previous = true;
      }
      context.stroke();
    }

    function update() {
      const index = Number(range.value), point = points[index];
      const reference = benchmark.get(point.date);
      const selected = point.value == null ? reason(point.reason) : rub(point.value);
      const status = point.state === "closed_session" ? " · Цена предыдущей торговой сессии" : "";
      output.textContent = `${dayText(point.date)} · Портфель ${selected} · MCFTR ${rub(reference)}${status}`;
      range.setAttribute("aria-valuetext", dayText(point.date));
      onSelect(point.date);
      context.clearRect(0, 0, canvas.width, canvas.height);
      context.fillStyle = "#d8e4ee";
      context.fillRect(x(index), top, 1, height);
      line(point => benchmark.get(point.date), "#ad590d", [6, 4]);
      line(point => point.value, "#2864ca", []);
    }

    range.addEventListener("input", update);
    update();
  }

  return {defaultFilters, query, render, draw, reason};
})();
