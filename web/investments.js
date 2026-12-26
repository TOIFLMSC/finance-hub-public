"use strict";

globalThis.financeInvestments = (() => {
  const labels = {
    disconnected: "Требуется подключение",
    loading: "Обновляем оценку",
    ready: "Оценка получена",
    empty: "Открытые портфели не найдены",
    partial: "Частичные данные",
    stale: "Последняя полная оценка",
    error: "Не удалось обновить инвестиции",
    closed: "Счёт закрыт",
    pending: "Счёт открывается",
    unsupported: "Оценка недоступна",
    unavailable: "Данные счёта недоступны",
  };
  const reasons = {
    access_denied: "Счёт недоступен этому ключу",
    account_not_visible: "Банк перестал возвращать счёт",
    account_opening: "Банк открывает счёт",
    closed_account: "Счёт закрыт",
    invest_box_unsupported: "API банка не оценивает Инвесткопилку",
    invalid_response: "Банк вернул неполные данные",
    invalid_ca_file: "Не удалось загрузить сертификат",
    invalid_token: "Банк отклонил ключ",
    rate_limit: "Ограничение частоты запросов",
    storage_unavailable: "Локальное хранилище временно недоступно",
    token_storage_failed: "Не удалось прочитать локальный ключ",
    timeout: "Банк не ответил вовремя",
    tls_verification_failed: "Не удалось подтвердить сертификат банка",
    unavailable: "Сервис банка временно недоступен",
    unexpected_currency: "Банк вернул сумму в другой валюте",
    unexpected_redirect: "Банк вернул неожиданный адрес",
    unsupported_account: "Этот тип счёта пока не поддерживается",
    unverified_scope: "Права ключа не подтверждены",
    window_elapsed: "Ответ пришёл за пределами окна снимка",
    write_access: "Нужен ключ только на чтение",
  };
  const accountTypes = {
    ACCOUNT_TYPE_TINKOFF: "Брокерский счёт",
    ACCOUNT_TYPE_TINKOFF_IIS: "ИИС",
    ACCOUNT_TYPE_INVEST_BOX: "Инвесткопилка",
  };
  const allocationLabels = {
    share:"Акции", bond:"Облигации", etf:"Фонды", cash:"Денежные остатки",
    futures:"Фьючерсы", option:"Опционы", structured:"Структурные продукты",
  };
  const timeFormat = new Intl.DateTimeFormat("ru-RU", {dateStyle:"short", timeStyle:"short", timeZone:"Europe/Moscow"});
  const dayFormat = new Intl.DateTimeFormat("ru-RU", {dateStyle:"short", timeZone:"Europe/Moscow"});
  const number = new Intl.NumberFormat("ru-RU", {maximumFractionDigits:9});
  const percentage = new Intl.NumberFormat("ru-RU", {style:"percent", maximumFractionDigits:1});
  const allocationShare = ratio => ratio>0 && ratio<0.0005 ? "<0,1\u00a0%" : percentage.format(ratio);
  const rubles = new Intl.NumberFormat("ru-RU", {style:"currency", currency:"RUB"});
  const currencies = new Map();
  let amountsHidden = false;
  const escape = value => String(value).replace(/[&<>"']/g, char => ({
    "&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;",
  })[char]);
  const validNumber = value => typeof value === "string" && /^-?\d+(\.\d+)?$/.test(value);
  const amount = money => {
    if (!money || !validNumber(money.value) || !/^[A-Z]{3}$/.test(money.currency)) return "Нет данных";
    if (amountsHidden) return "••••";
    if (!currencies.has(money.currency)) {
      currencies.set(money.currency, new Intl.NumberFormat("ru-RU", {
        style:"currency", currency:money.currency, minimumFractionDigits:0, maximumFractionDigits:2,
      }));
    }
    return escape(currencies.get(money.currency).format(money.value));
  };
  const numberText = value => validNumber(value) ? escape(number.format(value)) : "Нет данных";
  const formattedDate = (format, value) => value && Number.isFinite(Date.parse(value))
    ? escape(format.format(new Date(value))) : "";
  const reasonText = reason => reason
    ? (Object.hasOwn(reasons, reason) ? reasons[reason] : "Источник не подтвердил данные") : "";
  const label = state => Object.hasOwn(labels, state) ? labels[state] : "Данные недоступны";
  const accountHref = id => `#invest/${escape(encodeURIComponent(id))}`;

  function readRoute(hash) {
    const path = hash.split("?")[0];
    if (path === "#spend/analytics") return {section:"spend-analytics"};
    if (path === "#spend/operations") return {section:"spend-operations"};
    if (hash === "#settings") return {section:"settings"};
    if (hash === "#subscriptions") return {section:"subscriptions"};
    if (hash === "#invest") return {section:"invest", account:null};
    if (path === "#invest/capital") return {section:"invest", capital:true, account:null};
    if (hash === "#invest/operations") return {section:"invest", journal:true, account:null};
    const analytics = /^#invest\/(analytics|payouts)(?:\/([^/]+))?$/.exec(path);
    if (analytics) {
      try {
        return {section:"invest", analytic:analytics[1], account:analytics[2] ? decodeURIComponent(analytics[2]) : null};
      } catch {
        return {section:"invest", invalid:true};
      }
    }
    if (hash.startsWith("#invest/")) {
      try {
        const journal = hash.startsWith("#invest/operations/");
        const prefix = journal ? "#invest/operations/" : "#invest/";
        const account = decodeURIComponent(hash.slice(prefix.length));
        return account ? {section:"invest", account, journal} : {section:"invest", invalid:true};
      } catch {
        return {section:"invest", invalid:true};
      }
    }
    return {section:"spend"};
  }

  function renderHero(overview, state) {
    const asOf = formattedDate(timeFormat, overview.asOf);
    const counts = overview.coverage;
    const partial = valuationState(overview) === "partial";
    const title = partial ? "Подтверждённый подытог" : overview.state==="ready" ? "Текущая стоимость" : label(overview.state);
    const unavailable = !overview.total && overview.state!=="loading" ? label(overview.state) : "";
    const daily = overview.daily?.amount;
    return `<h1>Портфели</h1>
      <div class="overview">
      ${globalThis.financeDashboard.graph(state.history,state.days || 91,amount(overview.total),title,unavailable)}
      ${globalThis.financeDashboard.payouts(state.homeActivity,state.homeError||unavailable,amount)}
      </div>
      <div class="overview-status note">
        ${partial ? label(overview.state) : ""}
        ${asOf ? "Снимок "+asOf+" МСК" : "Время оценки пока неизвестно"}
        ${counts?.known ? ` · Оценено ${counts.assessed} из ${counts.known} счетов` : ""}
        ${daily ? ` · За день по данным брокера · ${amount(daily)}` : ""}
        ${overview.lastOutcome === "unchanged" && overview.state === "ready" ? " · Без изменений" : ""}
      </div>`;
  }

  function renderCards(overview, options = {}) {
    if (!overview.accounts?.length) {
      const empty = overview.state === "disconnected"
        ? "Добавьте ключ только для чтения через команду настройки в README."
        : label(overview.state);
      return `<p class="panel invest-empty">${empty}</p>`;
    }
    const sort = options.sort || "source";
    const accounts = [...overview.accounts];
    const badge = a => amountsHidden ? "" : globalThis.financePlan?.badge(a.replenishment) || "";
    const textSort = (a,b) => a.name.localeCompare(b.name,"ru");
    const numberSort = key => (a,b) => (Number(b[key]?.value ?? -Infinity)-Number(a[key]?.value ?? -Infinity)) || textSort(a,b);
    if (sort === "name") accounts.sort(textSort);
    if (sort === "value") accounts.sort(numberSort("total"));
    if (sort === "daily") accounts.sort((a,b)=>(Number(b.daily?.amount?.value ?? -Infinity) -
      Number(a.daily?.amount?.value ?? -Infinity)) || textSort(a,b));
    if (options.table) return `<div class="invest-sheet invest-table"><table><thead><tr>
      <th scope="col">Портфель</th><th scope="col">Стоимость</th><th scope="col">За сессию</th><th scope="col">Состояние</th>
      </tr></thead><tbody>${accounts.map(account=>`<tr><th scope="row"><a href="${accountHref(account.id)}">${escape(account.name)}${badge(account)}</a></th>
      <td>${amount(account.total)}</td><td>${amount(account.daily?.amount)}</td>
      <td>${reasonText(account.reason) || label(account.state)}</td></tr>`).join("")}</tbody></table></div>`;
    if (!options.cards) {
      const total = Number(overview.total?.value);
      const complete = overview.state==="ready" && total>0;
      const icons = ["M3 7h18v13H3z M8 7V4h8v3 M3 12q9 4 18 0 M12 12v3", "M12 2 3 6v5q0 7 9 11 9-4 9-11V6z M8 12l3 3 5-6", "M2 9l10-6 10 6H2z M5 12v6m7-6v6m7-6v6M2 21h20", "M2 14l8-4 1-7q1-2 2 0l1 7 8 4v2l-8-2-1 5 3 2H8l3-2-1-5-8 2z"];
      return `<div class="accountbook">
        <div class="arow labels"><span>Счёт</span><span>Доля капитала</span><span>За сессию</span><span>Стоимость</span></div>
        ${accounts.map(account=>{
          const share = complete && account.state==="ready" && account.total?.currency===overview.total.currency
            && validNumber(account.total.value) ? Number(account.total.value)/total : null;
          const change=account.daily?.amount;
          const k=overview.accounts.indexOf(account)%icons.length;
          return `<a class="arow tone-${k}" href="${accountHref(account.id)}">
            <span class="account-name"><i class="symbol"><svg width="19" height="19" viewBox="0 0 24 24" aria-hidden="true"><path d="${icons[k]}"/></svg></i>
            <span>${escape(account.name)}${badge(account)}${account.state==="ready"&&!account.reason?"":`<small>${reasonText(account.reason)||label(account.state)}</small>`}</span></span>
            <span class="share">${share==null?"—":`${share>=0&&share<=1?`<progress value="${share}" max="1" aria-hidden="true"></progress>`:""}${percentage.format(share)}`}</span>
            <span class="delta ${Number(change?.value)<0?"negative":""}"><span class="visually-hidden">За день · ${amount(change)}</span><span aria-hidden="true">${Number(change?.value)>0?"+":""}${amount(change)}</span></span>
            <strong>${amount(account.total)}</strong><span aria-hidden="true">›</span></a>`;
        }).join("")}</div>`;
    }
    return `<div class="invest-grid">${accounts.map(account => `
      <a class="invest-card" href="${accountHref(account.id)}">
        <span>${escape(accountTypes[account.type] || "Портфель")}</span>
        <h3>${escape(account.name)}</h3>${badge(account)}
        <strong>${amount(account.total)}</strong>
        ${account.state === "ready" ? `<span class="invest-card-note">За день · ${amount(account.daily?.amount)}</span>` : ""}
        <span class="invest-card-note">${reasonText(account.reason) || label(account.state)}</span>
      </a>`).join("")}</div>`;
  }

  function renderBalances(portfolio) {
    if (!portfolio.balances) {
      return `<p class="note">${reasonText(portfolio.balancesReason) || "Нет данных об остатках"}</p>`;
    }
    const balances = portfolio.balances;
    const money = balances.money?.map(amount).join(" · ");
    const blocked = balances.blocked?.map(amount).join(" · ");
    return `<dl class="invest-facts"><div><dt>Доступно</dt><dd>${money || "Нет валютных остатков"}</dd></div>
      <div><dt>Заблокировано</dt><dd>${blocked || "Нет заблокированных остатков"}</dd></div></dl>
      ${balances.state === "loading" ? '<p class="note">Банк ещё уточняет остатки.</p>' : ""}`;
  }

  function renderAllocation(snapshot, activity, filter) {
    const breakdown = activity?.allocation;
    const sectors = breakdown?.sectors;
    const bySector = filter === "sectors" && sectors && Object.keys(sectors).length;
    const current = bySector ? sectors : breakdown?.classes;
    const cash = snapshot.classValues?.cash;
    const values = bySector ? Object.fromEntries(Object.entries(sectors)
      .map(([key,row])=>[key,{value:row.valuation,currency:"RUB"}])) : snapshot.classValues || {};
    if (bySector && cash) values["Денежные остатки"] = cash;
    const entries = Object.entries(values).filter(([kind, value]) =>
      (bySector || Object.hasOwn(allocationLabels, kind)) && value?.currency === "RUB" &&
      validNumber(value.value) && Number.isFinite(Number(value.value)));
    const controls = sectors && Object.keys(sectors).length ? `<label>Разрез<select id="home-allocation" data-home-filter="allocation">
      <option value="classes"${bySector ? "" : " selected"}>По классам</option>
      <option value="sectors"${bySector ? " selected" : ""}>По секторам</option></select></label>` : "";
    const heading = `<header><h2>Состав портфеля</h2>${controls}</header>`;
    if (!entries.length) return `<section class="invest-sheet">${heading}<p class="note">В этой разбивке пока нет оценок в рублях.</p></section>`;
    entries.sort((a, b) => Math.abs(Number(b[1].value)) - Math.abs(Number(a[1].value)));
    const total = snapshot.total?.currency === "RUB" ? Number(snapshot.total.value) : 0;
    const subtotal = entries.reduce((sum, [,value]) => sum + Number(value.value), 0);
    const sharesKnown = Number.isFinite(total) && total > 0 && subtotal <= total * 1.00001 &&
      entries.every(([,value]) => Number(value.value) >= 0);
    const coverage = sharesKnown && subtotal < total * 0.99999
      ? `<p class="note">Распределено ${escape(allocationShare(subtotal / total))} стоимости снимка.</p>`
      : sharesKnown ? "" : '<p class="note">Доли не рассчитаны для этого снимка.</p>';
    const rub = value => {
      if (value == null) return "—";
      if (!validNumber(value)) return "Нет данных";
      return amountsHidden ? "••••" : rubles.format(value);
    };
    const colors = ["#128062","#6092d9","#a28ad7","#df954d","#319a9b","#d77869","#64749d"];
    let used = 0;
    const tips=[];
    const segments = sharesKnown ? entries.map(([kind,value], index) => {
      const before = used;
      used += Math.max(0,Number(value.value)/total*100);
      tips.push([Math.min(100,used),`${allocationLabels[kind]||kind} · ${amount(value)} · ${allocationShare(Number(value.value)/total)}`]);
      return `${colors[index % colors.length]} ${Math.min(100,before)}% ${Math.min(100,used)}%`;
    }) : [];
    if (used < 100){segments.push(`#dce4d9 ${used}% 100%`);tips.push([100,"Без разбивки по группам"]);}
    return `<section class="invest-sheet">
      <div class="home-allocation">${heading}
      ${sharesKnown ? `<div class="home-ring" aria-hidden="true" data-home-ring="conic-gradient(${segments.join(",")})" data-invest-ring="${escape(JSON.stringify(tips))}">
        <span>${escape(allocationShare(Math.min(1,subtotal/total)))}<small>${bySector ? "по секторам" : "по классам активов"}</small></span></div>` : ""}
      <div class="invest-table">${coverage}<table><thead><tr><th scope="col">${bySector ? "Сектор" : "Класс"}</th>
      <th scope="col">Оценка</th>${current ? '<th scope="col">Себестоимость</th><th scope="col">Результат</th>' : ""}
      <th scope="col">Доля</th></tr></thead>
      <tbody>${entries.map(([kind,value], index) => {
        const ratio = sharesKnown ? Math.min(1, Number(value.value) / total) : null;
        const meta = current?.[kind];
        const swatch = sharesKnown ? `<i class="home-swatch" data-home-swatch="${colors[index % colors.length]}" aria-hidden="true"></i>` : "";
        const label = escape(allocationLabels[kind] || kind);
        const name = `${swatch}<span>${label}</span>`;
        const group = meta?.instruments?.length ? `<details data-home-details="allocation-${escape(kind)}">
          <summary>${name}<small>${meta.instruments.length}</small></summary>
          <ul>${meta.instruments.map(item=>`<li>${escape(item.label)}</li>`).join("")}</ul></details>` : `<span class="allocation-name">${name}</span>`;
        const gain = Number(meta?.priceGain);
        const tone = gain>0 ? "positive" : gain<0 ? "negative" : "";
        return `<tr><th scope="row">${group}</th><td>${rub(value.value)}</td>
          ${current ? `<td>${rub(meta?.cost)}</td><td class="${tone}">${rub(meta?.priceGain)}</td>` : ""}
          <td class="allocation-share">${ratio === null ? "—" : escape(allocationShare(ratio))}</td></tr>`;
      }).join("")}</tbody></table></div></div>
      ${current ? '<p class="note">Облигации участвуют в оценке секторов при наличии НКД. Себестоимость и результат относятся к текущим позициям в рублях.</p>' : ""}</section>`;
  }

  const valuationState = snapshot => snapshot.snapshotState || snapshot.state;
  function headline(snapshot, history) {
    const past = history?.statistics;
    const regular = history?.receivedYtd;
    const rub = value => value == null ? "—" : amount({value,currency:"RUB"});
    const rate = validNumber(past?.xirr) ? numberText(past.xirr) + "%" : "—";
    const explain = code => escape(globalThis.financeAnalytics?.reason(code) || "Нужна подтверждённая история");
    return `<dl class="invest-headline">
      <div><dt>${valuationState(snapshot) === "partial" ? "Подтверждённый подытог" : "Стоимость"}</dt><dd>${amount(snapshot.total)}</dd>${past?.netContributions != null ? `<small>Чистые взносы с начала года · ${rub(past.netContributions)}</small>` : ""}</div>
      <div><dt>За сессию</dt><dd>${amount(snapshot.daily?.amount)}</dd>
        ${validNumber(snapshot.daily?.percent) ? `<small>${numberText(snapshot.daily.percent)}%</small>` : ""}</div>
      <div><dt>Прибыль с начала года</dt><dd>${rub(past?.profit)}</dd><small>${past?.profit != null && past?.from
        ? `${past.from.split("-").reverse().join(".")} — ${past.through.split("-").reverse().join(".")}` : explain(past?.profitReason)}</small></div>
      <div><dt>Годовой XIRR с начала года</dt><dd>${rate}</dd><small>${past?.xirr==null?explain(past?.profitReason||past?.xirrReason):"С учётом внешних потоков"}</small></div>
      <div><dt>Пассивный доход · получено с начала года</dt><dd>${rub(regular?.value)}</dd>
        <small>Дивиденды и купоны, RUB${regular?.active && !regular.complete ? " · часть истории" : ""}</small></div></dl>`;
  }

  function renderCapital(overview, activity, allocation, goal, error) {
    const asOf = formattedDate(timeFormat, overview.asOf);
    return `<div class="invest-title"><h1>Мой капитал</h1>
      <p>${asOf ? `Снимок Т‑Инвестиций · ${asOf} МСК · ` : ""}${label(valuationState(overview))}
        ${overview.coverage?.known && valuationState(overview) !== "stale" ? ` · Оценено ${overview.coverage.assessed} из ${overview.coverage.known} счетов` : ""}</p></div>
      ${headline(overview,activity)}
      <div class="invest-scope-links"><a href="#invest/analytics">Аналитика всех счетов</a><a href="#invest/payouts">Календарь выплат</a></div>
      <div class="detail-pair">${renderAllocation(overview,activity,allocation)}${goal}
      ${!amountsHidden && overview.total ? globalThis.financeDashboard.payouts(activity,error,amount) : ""}</div>
      <section class="invest-section"><h2>Счета в обзоре</h2>${renderCards(overview)}</section>`;
  }

  function positionName(position) {
    return position.ticker || position.figi || position.instrumentUid || "Актив";
  }

  function renderPositions(positions) {
    if (!positions?.length) return '<p class="empty">Позиции недоступны или в портфеле нет бумаг.</p>';
    return `<div class="invest-table" role="region" aria-label="Таблица позиций" tabindex="0">
      <table><thead><tr><th>Актив</th><th>Количество</th><th>Цена</th><th>Валюта цены</th><th>Оценка</th></tr></thead>
      <tbody>${positions.map((position, index) => `<tr>
      <td>${amountsHidden ? escape(positionName(position)) : `<button type="button" class="link" data-invest-asset="${index}">${escape(positionName(position))}</button>`}</td>
      <td>${amountsHidden ? "••••" : numberText(position.quantity)}</td><td>${amount(position.currentPrice)}</td>
      <td>${escape(position.currentPrice?.currency || "Нет данных")}</td>
      <td>${position.marketValue ? amount(position.marketValue) : "Нет данных об оценке"}</td></tr>`).join("")}
      </tbody></table></div>`;
  }

  function renderPortfolio(state,goal) {
    const portfolio = state.portfolio;
    if (state.route.invalid || state.missing) return '<h2>Портфель не найден</h2><p>Проверьте ссылку или выберите портфель из списка.</p>';
    if (!portfolio) {
      const disconnected = state.overview?.state === "disconnected";
      const message = state.portfolioError || state.error ? "Данные портфеля недоступны"
        : disconnected ? "Добавьте ключ только для чтения, чтобы открыть портфель."
          : "Загружаем данные портфеля…";
      return `<h1>Портфель</h1><p>${message}</p>${state.overview?.total
        ? `<a class="invest-back space" href="#invest/capital">Мой капитал · ${amount(state.overview.total)}</a>` : ""}`;
    }
    const closedDate = formattedDate(dayFormat, portfolio.closedAt);
    const asOf = formattedDate(timeFormat, portfolio.asOf);
    return `<div class="invest-portfolio-heading invest-title"><div><h1>${escape(portfolio.name)}</h1>
      <p class="note">${escape(accountTypes[portfolio.type] || "Портфель")} · ${label(portfolio.state)}
      ${closedDate && portfolio.state === "closed" ? ` · ${closedDate}` : ""}</p></div></div>
      ${reasonText(portfolio.reason) ? `<p class="note">${reasonText(portfolio.reason)}</p>` : ""}
      ${asOf ? `<p class="note">Снимок Т‑Инвестиций · ${asOf} МСК</p>` : ""}
      ${portfolio.state === "ready" ? headline(portfolio,state.homeActivity) : portfolio.total ? `<p>${amount(portfolio.total)}</p>` : ""}
      ${amountsHidden || portfolio.state!=="ready" || state.error ? "" : globalThis.financePlan?.render(state.plan) || ""}
      <a class="invest-back space" href="#invest/operations/${escape(encodeURIComponent(portfolio.id))}">${portfolio.state === "closed" ? "Архив операций" : "Журнал этого счёта"}</a>
      <a class="invest-back" href="#invest/analytics/${escape(encodeURIComponent(portfolio.id))}">Аналитика этого счёта</a>
      <a class="invest-back" href="#invest/payouts/${escape(encodeURIComponent(portfolio.id))}">Календарь выплат</a>
      <article class="panel space positions"><div class="between"><h2>Позиции</h2>
        ${portfolio.positions?.length ? '<input type="search" id="home-position-search" placeholder="Тикер или код" aria-label="Поиск по позициям">' : ""}
      </div>${renderPositions(portfolio.positions)}<p class="empty" hidden>Совпадений нет.</p></article>
      <div class="detail-pair">${renderAllocation(portfolio,state.homeActivity,state.homeFilters?.allocation)}${goal}
      <article class="panel space"><h3>Денежные остатки</h3>${renderBalances(portfolio)}</article></div>`;
  }

  const visibleAccount = (account,showInactive) => showInactive || (
    account.status!=="ACCOUNT_STATUS_CLOSED" && !["closed","unsupported"].includes(account.state));

  function renderInvestments(view, state) {
    const full = state.overview || {state:state.error ? "error" : "loading"};
    const options = state.homePrefs || {};
    const accounts = (full.accounts||[]).filter(account=>visibleAccount(account,options.showInactive));
    const visible = new Set(accounts.map(account=>account.id));
    if(state.route.account && !visible.has(state.route.account) && full.accounts?.some(a=>a.id===state.route.account)){
      view.innerHTML='<p class="panel">Этот счёт скрыт настройками. <a href="#invest">К активным портфелям</a></p>';
      return;
    }
    const overview=full.coverage&&accounts.length<full.accounts?.length?{...full,accounts,coverage:{...full.coverage,known:accounts.length,
      assessed:Math.min(full.coverage.assessed??accounts.length,accounts.length),
      excluded:(full.coverage.excluded||[]).filter(item=>visible.has(item.id))}}:{...full,accounts};
    state={...state,overview};
    const detail = state.route.account || state.route.capital || state.route.invalid;
    const isHome = !state.route.analytic && !state.route.journal;
    amountsHidden = isHome && Boolean(options.masked);

    const hasDetail = isHome && (state.route.capital ? overview.total : state.portfolio?.state === "ready");
    const tools = globalThis.financeInvestHomeTools;
    let home = "", goal = "";
    if (hasDetail && amountsHidden) home = '<p class="note space">Денежные графики, котировки и цель скрыты.</p>';
    if (hasDetail && !amountsHidden && tools) {
      const total = state.route.capital ? overview.total : state.portfolio.total;
      const goalBase = state.route.capital && valuationState(overview) === "partial" ? null : total;
      goal = tools.renderGoal(state.homeScope?.goal,goalBase);
      const market = tools.market(state.homeActivity,state.homeScope?.watch,state.homeFilters?.moverCurrency,state.homeFilters?.rankBy);
      home = market + globalThis.financeInvestHome.render(state.homeActivity,state.route.account,state.homeFilters,
        state.homeError,state.homeRefreshError,state.homeRefreshing,"");
    }
    const controls = `<div class="home-actions">
      ${detail ? "" : `<label>Порядок счетов<select id="home-list-sort">
        ${Object.entries({source:"Как у брокера",name:"По названию",value:"По стоимости",daily:"За сессию"})
          .map(([key,label])=>`<option value="${key}"${key===options.sort ? " selected" : ""}>${label}</option>`).join("")}
        </select></label><button class="light" type="button" id="home-list-mode">${options.table ? "Карточки" : options.cards ? "Список" : "Таблица"}</button>`}</div>`;
    const exclusions = overview.coverage?.excluded || [];
    const coverage = exclusions.length
      ? `<details class="invest-coverage"><summary>Счета вне текущей оценки</summary><ul>
        ${exclusions.map(item => {
          const account = overview.accounts?.find(entry => entry.id === item.id);
          return `<li>${account ? `${escape(account.name)} · ` : ""}${reasonText(item.reason)}</li>`;
        }).join("")}</ul></details>` : "";
    const workspace = state.route.analytic === "analytics" && globalThis.financeInvestAnalysis;
    view.innerHTML = `<div class="invest-view${isHome || workspace ? " invest-overview-home" : ""}">
      ${isHome && !detail ? renderHero(overview, state) : ""}
      ${overview.error ? `<p class="note invest-source-error" role="status">${reasonText(overview.error)}</p>` : ""}
      ${coverage}
      <section class="invest-section${isHome&&!detail?" panel accounts-panel":""}">
        ${state.route.analytic ? (workspace || globalThis.financeAnalytics).render(state) : state.route.journal ? globalThis.financeJournal.renderJournal({
          accounts:overview.accounts || [], filters:state.filters, journal:state.journal,
          report:state.report, requestError:state.journalError,
        }) : `<div class="home-route-controls">${detail ? '<a class="invest-back" href="#invest">← Портфели</a>' : `<h2>Мои счета <sup>${accounts.length}</sup></h2>`}
        ${controls}</div>
        ${state.route.capital ? renderCapital(overview,state.homeActivity,state.homeFilters?.allocation,goal,state.homeError) : detail ? renderPortfolio(state,goal) : renderCards(overview,options)}${home}`}
      </section></div>`;
  }

  function assetDetails(position) {
    return `<h2 id="dialog-title">${escape(positionName(position))}</h2>
      <dl class="invest-facts"><div><dt>Количество</dt><dd>${numberText(position.quantity)}</dd></div>
      <div><dt>Цена</dt><dd>${amount(position.currentPrice)}</dd></div>
      <div><dt>Оценка позиции</dt><dd>${amount(position.marketValue)}</dd></div></dl>
      ${position.instrumentUid ? '<p id="invest-live-quote" class="note" hidden></p>' : ""}
      ${position.instrumentUid ? '<button type="button" class="light space" id="invest-market-request">Загрузить котировки и события</button><section id="invest-asset-market" class="space"></section>' : ""}`;
  }

  return {readRoute, renderInvestments, assetDetails, visibleAccount};
})();
