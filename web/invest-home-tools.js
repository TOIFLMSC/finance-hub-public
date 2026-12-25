"use strict";

globalThis.financeInvestHomeTools = (() => {
  const escape = value => String(value).replace(/[&<>"']/g, char => ({
    "&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;",
  })[char]);
  const formatters = new Map();
  function money(value, currency = "RUB") {
    if (!formatters.has(currency)) formatters.set(currency,new Intl.NumberFormat("ru-RU",{
      style:"currency", currency, maximumFractionDigits:2,
    }));
    return escape(formatters.get(currency).format(value));
  }
  const dateTime = new Intl.DateTimeFormat("ru-RU", {dateStyle:"short", timeStyle:"short", timeZone:"Europe/Moscow"});
  const percent = new Intl.NumberFormat("ru-RU", {maximumFractionDigits:2, signDisplay:"exceptZero"});
  const signed = amount => (Number(amount.value) > 0 ? "+" : "") + money(amount.value,amount.currency);
  const ticker = row => row.ticker && row.ticker !== row.label ? `<small>${escape(row.ticker)}</small>` : "";
  const closeChange = value => percent.format(Number(value)) + "%";
  const compareDays = row => `${escape(row.previousCloseDay)} — ${escape(row.closeDay)}`;
  function market(data, watched = [], currencyFilter = "", rankBy = "daily") {
    if (!data) return "";
    const quotes = data.quotes || [], movers = data.movers || [];
    const currencies = [...new Set(movers.map(row=>row.daily.currency))].sort();
    const currency = currencies.includes(currencyFilter) ? currencyFilter : currencies.includes("RUB") ? "RUB" : currencies[0];
    const selected = quotes.filter(row=>watched.includes(row.key));
    const byClose = rankBy === "close";
    const valueOf = row => Number(byClose ? row.closeChange : row.daily.value);
    const observations = byClose ? quotes.filter(row=>row.closeChange != null)
      .sort((a,b)=>b.closeDay.localeCompare(a.closeDay) || b.previousCloseDay.localeCompare(a.previousCloseDay)) : [];
    const pair = observations[0];
    const source = byClose ? observations.filter(row=>row.closeDay === pair.closeDay && row.previousCloseDay === pair.previousCloseDay)
      : movers.filter(row=>row.daily.currency === currency);
    const sorted = source.sort((a,b)=>valueOf(b)-valueOf(a));
    const items = rows => rows.map(row=>`<li><span>${escape(row.label)}${ticker(row)}</span>
      <strong class="${valueOf(row) > 0 ? "home-up" : "home-down"}">${byClose ? closeChange(row.closeChange) : signed(row.daily)}</strong></li>`).join("");
    const ranking = rows => rows.length ? `<ul class="home-market-list">${items(rows.slice(0,5))}</ul>
      ${rows.length > 5 ? `<details data-home-details="movers-${valueOf(rows[0])>0 ? "up" : "down"}"><summary>Ещё ${rows.length-5}</summary><ul class="home-market-list">${items(rows.slice(5))}</ul></details>` : ""}`
      : '<p class="empty">В этой группе нет позиций с доступным изменением.</p>';
    return `<section class="home-activity" aria-label="Рынок">
      <article class="panel home-widget"><header><h2>Мои котировки</h2></header>
        ${selected.length ? `<ul class="home-quotes">${selected.map(row=>`<li><strong>${escape(row.label)}</strong>
          <span>${money(row.price.value,row.price.currency)}</span><small>${row.asOf ? `Снимок ${escape(dateTime.format(new Date(row.asOf)))} МСК` : ""}</small>
          ${row.closeChange != null ? `<small>${closeChange(row.closeChange)} по закрытиям · ${compareDays(row)}</small>` : ""}</li>`).join("")}</ul>`
          : '<p class="empty">Выберите бумаги из этого портфеля, чтобы видеть их цены здесь.</p>'}
        ${quotes.length ? `<details data-home-details="watchlist"><summary>Выбрать котировки</summary>
          <fieldset class="home-watch"><legend>Инструменты портфеля</legend>${quotes.map(row=>`<label>
          <input type="checkbox" data-watch-quote="${escape(row.key)}"${watched.includes(row.key) ? " checked" : ""}> ${escape(row.label)}</label>`).join("")}</fieldset></details>`
          : '<p class="note">В текущем снимке нет цен для списка.</p>'}</article>
      <section class="home-movers"><div class="home-movers-header"><p class="note">${byClose
        ? pair ? `Общий интервал закрытий · ${compareDays(pair)}` : "Для сравнения нужны сохранённые цены закрытия."
        : "Дневной вклад по данным брокерского снимка."}</p>
        <div class="home-actions"><label>Рейтинг<select id="home-rankBy" data-home-filter="rankBy">
          <option value="daily"${byClose ? "" : " selected"}>По денежному вкладу</option>
          <option value="close"${byClose ? " selected" : ""}>По изменению цены, %</option></select></label>
        ${!byClose && currencies.length > 1 ? `<label>Валюта<select id="home-moverCurrency" data-home-filter="moverCurrency">
        ${currencies.map(code=>`<option${code === currency ? " selected" : ""}>${escape(code)}</option>`).join("")}</select></label>` : ""}</div></div>
        <div class="home-widget-grid">
        <article class="panel home-widget"><header><h2>${byClose ? "Рост между закрытиями" : "Рост за сессию"}</h2></header>${ranking(sorted.filter(row=>valueOf(row)>0))}</article>
        <article class="panel home-widget"><header><h2>${byClose ? "Снижение между закрытиями" : "Снижение за сессию"}</h2></header>${ranking(sorted.filter(row=>valueOf(row)<0).reverse())}</article>
        </div></section></section>`;
  }
  const numeric = (input, key) => input[key] === "" || input[key] == null ? NaN : Number(input[key]);
  function validateGoal(input) {
    const values = {type:input.type, target:numeric(input,"target"), contribution:numeric(input,"contribution"),
      annual:numeric(input,"annual"), yield:numeric(input,"yield")};
    if (!["capital","income"].includes(values.type) || !(values.target > 0 && values.target <= 1e12)
        || !(values.contribution >= 0 && values.contribution <= 1e9) || !(values.annual > -100 && values.annual <= 100)
        || (values.type === "income" && !(values.yield > 0 && values.yield <= 100))) return null;
    if (values.type === "capital") values.yield = 0;
    return values;
  }
  function project(current, goal) {
    const monthly = Math.pow(1 + goal.annual/100,1/12);
    const valueOf = amount => goal.type === "income" ? amount * goal.yield/100 : amount;
    const values = [valueOf(current)];
    let point = current;
    let reached = values[0]>=goal.target ? 0 : null;
    for(let month=1;month<=720 && reached===null;month+=1){
      point = point*monthly+goal.contribution;
      values.push(valueOf(point));
      if(values.at(-1)>=goal.target) reached=month;
    }
    return {values,reached};
  }
  function goalChart(projection, target) {
    const values = projection.values;
    const end = values.length-1;
    if (!end) return "";
    const max = Math.max(target,...values);
    const chart = values.map((value,index)=>`${(index*100/end).toFixed(2)}% ${(100-value*100/max).toFixed(2)}%`).join(",");
    return `<figure class="home-goal-chart" aria-label="Траектория к цели">
      <div class="home-goal-plot" aria-hidden="true" data-home-target="${(100-target*100/max).toFixed(2)}%">
        <div data-home-clip="polygon(0 100%,${chart},100% 100%)"></div></div>
      <figcaption><span>Сегодня</span><span>Через ${end} мес. · ${money(values.at(-1))}</span></figcaption></figure>`;
  }
  function renderGoal(saved, amount, draftType) {
    const goal = saved && validateGoal(saved);
    const base = amount?.currency === "RUB" ? Number(amount.value) : null;
    const fields = goal || {type:"capital", target:"", contribution:"0", annual:"", yield:""};
    const type = draftType || fields.type;
    const projection = goal && base != null && base >= 0 ? project(base,goal) : null;
    const progress = projection?.values[0];
    return `<article class="panel home-widget"><header><h2>Моя цель</h2></header>
      ${projection ? `<p class="home-total">${money(progress)} <small>из ${money(goal.target)}${goal.type === "income" ? " в год" : ""}</small></p>
        <progress class="goal-progress" max="${goal.target}" value="${progress}" aria-label="Достижение цели"></progress>
        ${progress<goal.target ? `<p>Осталось ${money(goal.target-progress)}</p>` : ""}
        <p class="note">${projection.reached === null ? "При этих параметрах цель не достигается за 60 лет." : projection.reached === 0 ? "Цель достигнута по расчёту." : `По сценарию · через ${projection.reached} мес.`}
          ${goal.type === "income" ? "Доход рассчитан по заданной ставке выплат." : ""}</p>
        ${goalChart(projection,goal.target)}` : `<p class="empty">${goal ? "Для сценария нужна текущая оценка портфеля в рублях." : "Задайте сумму и условия, чтобы увидеть путь к цели."}</p>`}
      <details data-home-details="goal"><summary>${goal ? "Изменить условия" : "Настроить цель"}</summary>
        <form id="home-goal-form" class="home-filters">
          <label>Цель<select name="type" id="home-goal-type">
            <option value="capital"${type === "capital" ? " selected" : ""}>Капитал</option>
            <option value="income"${type === "income" ? " selected" : ""}>Доход за год</option></select></label>
          <label>Сумма цели, ₽<input name="target" type="number" min=".01" max="1000000000000" step=".01" value="${escape(fields.target)}" required></label>
          <label>Пополнение в месяц, ₽<input name="contribution" type="number" min="0" max="1000000000" step=".01" value="${escape(fields.contribution)}" required></label>
          <label>Доходность за год, %<input name="annual" type="number" min="-99.99" max="100" step=".01" value="${escape(fields.annual)}" required></label>
          <label id="home-goal-yield-field"${type === "income" ? "" : " hidden"}>Ставка выплат за год, %
            <input name="yield" id="home-goal-yield" type="number" min=".01" max="100" step=".01" value="${escape(fields.yield || "")}"${type === "income" ? " required" : " disabled"}></label>
          <button class="decision" type="submit">Сохранить</button></form>
          <p class="note">Сценарий с постоянной ставкой и пополнением в конце месяца. Комиссии, налоги и инфляция не учтены.</p>
          <p id="home-goal-status" class="note" role="status"></p>
      </details></article>`;
  }
  return {market, renderGoal, validateGoal, project};
})();
