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
  const currencies = new Map();
  const escape = value => String(value).replace(/[&<>"']/g, char => ({
    "&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;",
  })[char]);
  const validNumber = value => typeof value === "string" && /^-?\d+(\.\d+)?$/.test(value);
  const amount = money => {
    if (!money || !validNumber(money.value) || !/^[A-Z]{3}$/.test(money.currency)) return "Нет данных";
    if (!currencies.has(money.currency)) {
      currencies.set(money.currency, new Intl.NumberFormat("ru-RU", {
        style:"currency", currency:money.currency, maximumFractionDigits:2,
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
    if (hash === "#subscriptions") return {section:"subscriptions"};
    if (hash === "#invest") return {section:"invest", account:null};
    if (path === "#invest/capital") return {section:"invest", capital:true, account:null};
    if (hash === "#invest/operations") return {section:"invest", journal:true, account:null};
    const analytics = /^#invest\/(analytics|payouts)(?:\/([^/]+))?$/.exec(hash);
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

  function renderHero(overview, showLink = false) {
    const asOf = formattedDate(timeFormat, overview.asOf);
    const counts = overview.coverage;
    const state = label(overview.state);
    const daily = overview.daily?.amount;
    const totalTitle = (overview.state === "partial" ||
      overview.state === "loading" && overview.snapshotState === "partial") ? "Подтверждённый подытог" : "Стоимость";
    return `<section class="invest-hero" aria-labelledby="invest-overall">
      <div><h1 id="invest-overall">${showLink ? "Портфели" : "Все портфели"}</h1>
      <span class="invest-kicker">${showLink ? "Мой капитал · " : ""}${totalTitle}</span><strong class="invest-total">${amount(overview.total)}</strong>
      <span>${asOf ? `Снимок ${asOf} МСК` : "Время оценки пока неизвестно"}</span></div>
      <div class="invest-summary"><span class="invest-status">${state}</span>
      ${counts?.known ? `<span>Оценено ${counts.assessed} из ${counts.known} счетов</span>` : ""}
      ${daily ? `<span>За день по данным брокера · ${amount(daily)}</span>` : ""}
      ${overview.lastOutcome === "unchanged" && overview.state === "ready" ? "<span>Без изменений</span>" : ""}
      ${showLink ? '<a class="invest-capital-link" href="#invest/capital">Открыть «Мой капитал» <span aria-hidden="true">→</span></a>' : ""}
      </div></section>`;
  }

  function renderCards(overview) {
    if (!overview.accounts?.length) {
      const empty = overview.state === "disconnected"
        ? "Добавьте ключ только для чтения через команду настройки в README."
        : label(overview.state);
      return `<p class="panel invest-empty">${empty}</p>`;
    }
    return `<div class="invest-grid">${overview.accounts.map(account => `
      <a class="invest-card" href="${accountHref(account.id)}">
        <span>${escape(accountTypes[account.type] || "Портфель")}</span>
        <h3>${escape(account.name)}</h3>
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

  function renderAllocation(snapshot) {
    const entries = Object.entries(snapshot.classValues || {}).filter(([kind, value]) =>
      Object.hasOwn(allocationLabels, kind) && value?.currency === "RUB" &&
      validNumber(value.value) && Number.isFinite(Number(value.value)));
    if (!entries.length) {
      return '<section class="invest-sheet"><h2>Состав портфеля</h2><p class="note">Обновите оценку, чтобы получить разбивку по классам активов.</p></section>';
    }
    entries.sort((a, b) => Math.abs(Number(b[1].value)) - Math.abs(Number(a[1].value)));
    const total = snapshot.total?.currency === "RUB" ? Number(snapshot.total.value) : 0;
    const subtotal = entries.reduce((sum, [,value]) => sum + Number(value.value), 0);
    const sharesKnown = Number.isFinite(total) && total > 0 && subtotal <= total * 1.00001 &&
      entries.every(([,value]) => Number(value.value) >= 0);
    const coverage = sharesKnown && subtotal < total * 0.99999
      ? `<p class="note">Распределено ${percentage.format(subtotal / total)} стоимости снимка.</p>`
      : sharesKnown ? "" : '<p class="note">Доли не рассчитаны для этого снимка.</p>';
    return `<section class="invest-sheet"><h2>Состав портфеля</h2>${coverage}
      <div class="invest-table"><table><thead><tr><th scope="col">Класс</th><th scope="col">Оценка</th><th scope="col">Доля</th></tr></thead>
      <tbody>${entries.map(([kind,value]) => {
        const ratio = sharesKnown ? Math.min(1, Number(value.value) / total) : null;
        return `<tr><th scope="row">${allocationLabels[kind]}</th><td>${amount(value)}</td>
          <td>${ratio === null ? "—" : `<span class="invest-weight"><meter min="0" max="1" value="${ratio}" aria-hidden="true"></meter>${percentage.format(ratio)}</span>`}</td></tr>`;
      }).join("")}</tbody></table></div></section>`;
  }

  function renderCapital(overview) {
    const asOf = formattedDate(timeFormat, overview.asOf);
    return `<div class="invest-title"><h1>Мой капитал</h1><p>${asOf ? `Снимок Т‑Инвестиций · ${asOf} МСК` : label(overview.state)}</p></div>
      <dl class="invest-headline"><div><dt>Стоимость</dt><dd>${amount(overview.total)}</dd></div>
      <div><dt>Изменение за сессию</dt><dd>${amount(overview.daily?.amount)}</dd></div></dl>
      <div class="invest-scope-links"><a href="#invest/analytics">Аналитика всех счетов</a><a href="#invest/payouts">Календарь выплат</a></div>
      ${renderAllocation(overview)}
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
      <td><button type="button" class="link" data-invest-asset="${index}">${escape(positionName(position))}</button></td>
      <td>${numberText(position.quantity)}</td><td>${amount(position.currentPrice)}</td>
      <td>${escape(position.currentPrice?.currency || "Нет данных")}</td>
      <td>${position.marketValue ? amount(position.marketValue) : "Нет данных об оценке"}</td></tr>`).join("")}
      </tbody></table></div>`;
  }

  function renderPortfolio(state) {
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
      ${closedDate && portfolio.state === "closed" ? ` · ${closedDate}` : ""}</p></div>
      <strong>${amount(portfolio.total)}</strong></div>
      ${reasonText(portfolio.reason) ? `<p class="note">${reasonText(portfolio.reason)}</p>` : ""}
      ${asOf ? `<p class="note">Снимок Т‑Инвестиций · ${asOf} МСК</p>` : ""}
      ${portfolio.state === "ready" ? `<p class="note">За день по данным брокера · ${amount(portfolio.daily?.amount)}
        ${validNumber(portfolio.daily?.percent) ? ` (${numberText(portfolio.daily.percent)}%)` : ""}</p>` : ""}
      <a class="invest-back space" href="#invest/operations/${escape(encodeURIComponent(portfolio.id))}">${portfolio.state === "closed" ? "Архив операций" : "Журнал этого счёта"}</a>
      <a class="invest-back" href="#invest/analytics/${escape(encodeURIComponent(portfolio.id))}">Аналитика этого счёта</a>
      <a class="invest-back" href="#invest/payouts/${escape(encodeURIComponent(portfolio.id))}">Календарь выплат</a>
      ${renderAllocation(portfolio)}
      <article class="panel space"><h3>Денежные остатки</h3>${renderBalances(portfolio)}</article>
      <article class="panel space"><h3>Позиции</h3>${renderPositions(portfolio.positions)}</article>`;
  }

  function renderInvestments(view, state) {
    const overview = state.overview || {state:state.error ? "error" : "loading"};
    const detail = state.route.account || state.route.capital || state.route.invalid;
    const isHome = !state.route.analytic && !state.route.journal;
    const exclusions = overview.coverage?.excluded || [];
    const coverage = exclusions.length
      ? `<details class="invest-coverage"><summary>Счета вне текущей оценки</summary><ul>
        ${exclusions.map(item => {
          const account = overview.accounts?.find(entry => entry.id === item.id);
          return `<li>${account ? `${escape(account.name)} · ` : ""}${reasonText(item.reason)}</li>`;
        }).join("")}</ul></details>` : "";
    view.innerHTML = `<div class="invest-view${isHome ? " invest-overview-home" : ""}">
      ${!isHome || !detail ? renderHero(overview, isHome) : ""}
      ${overview.error ? `<p class="note invest-source-error" role="status">${reasonText(overview.error)}</p>` : ""}
      ${coverage}
      <section class="invest-section">
        ${state.route.analytic ? globalThis.financeAnalytics.render(state) : state.route.journal ? globalThis.financeJournal.renderJournal({
          accounts:overview.accounts || [], filters:state.filters, journal:state.journal,
          report:state.report, requestError:state.journalError,
        }) : `${detail ? '<a class="invest-back" href="#invest">← Портфели</a>' : "<h2>Брокерские счета</h2>"}
        ${state.route.capital ? renderCapital(overview) : detail ? renderPortfolio(state) : renderCards(overview)}`}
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

  return {readRoute, renderInvestments, assetDetails};
})();
